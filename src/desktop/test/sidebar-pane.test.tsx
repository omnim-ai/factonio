// Rendered right-sidebar pane: registration and reveal, visibility-aware polling, strict session
// scope, All / Active filters, empty / loading / error states, workstream grouping and delivery
// units, spine stage detail strips, round history, card drawers, PR links and Copy card ID.
// Ported from the `runSidebarScenarios` smoke suite of tests/test_desktop_plugin.py.
import { afterEach, describe, expect, test } from 'bun:test'
import type { PluginContribution, UseQueryOptions } from '@hermes/plugin-sdk'
import type { Hit, HostNode, Mounted, MountOptions, QueryAnswer, QueryResult, RecordedQuery, Storage } from './harness'
import {
  byAttr, byCls, env, expandDisclosures, find, findAll, fire, get, isCardNode, makeStorage, mountArea, mountPage, mountPane,
  must, normText, patchHost, registerPlugin, revealCard, selectStage, text, textContent, tick, unitByKey,
} from './harness'

// --- fixtures (the approved design/preview.html data) -----------------------------------------

type Card = Record<string, unknown>
const NOW = Math.floor(Date.now() / 1000)
const T = (s: number) => NOW - s
const SIDEBAR = 'tozes-factonio-improve-factonio-sidebar'
const META = 'tozes-factonio-enrich-cards-metadata'
const PILL = 'tozes-factonio-statusbar-pill-counts'
const pr = (n: number) => ({ repo: 'tozes/factonio', number: n, url: `https://github.com/tozes/factonio/pull/${n}` })
const PR44 = pr(44)
const PR42 = pr(42)
const PR39 = pr(39)
const base: Card = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const card = (o: Card): Card => ({ ...base, ...o })
const sb = (o: Card) => card({ workstream: SIDEBAR, session_id: 'sess_9c41e2', ...o })
const meta = (o: Card) => card({ workstream: META, session_id: 'sess_51d0aa', ...o })
const pillWs = (o: Card) => card({ workstream: PILL, session_id: 'sess_0b77f3', ...o })
const gpt = { model: 'gpt-5', provider: 'openai' }

const CARDS: Card[] = [
  sb({ id: 't_4ab36a09', phase: 'define', status: 'done', title: '[define] Spec: hideable Factonio tab in the left sidebar', model: 'claude-opus-4-1', created_at: T(9000), started_at: T(8980), completed_at: T(8420), elapsed_seconds: 560, active_duration_seconds: 318, summary: 'Acceptance criteria written.' }),
  sb({ id: 't_4ab36a0b', phase: 'design', status: 'done', title: '[design] sidebar previews', parents: ['t_4ab36a09'], created_at: T(8400), started_at: T(8390), completed_at: T(7100), elapsed_seconds: 1290, active_duration_seconds: 744 }),
  sb({ id: 't_4ab36a0d', phase: 'implement', status: 'done', title: '[implement] Tabbed sidebar pane with scope, status and phase filters', parents: ['t_4ab36a0b'], pr: PR44, created_at: T(7000), started_at: T(6990), completed_at: T(4600), elapsed_seconds: 2390, active_duration_seconds: 1505 }),
  sb({ id: 't_4ab36a10', phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] Review PR #44 against SPEC.md', ...gpt, parents: ['t_4ab36a0d'], pr: PR44, created_at: T(4500), started_at: T(4490), completed_at: T(4010), elapsed_seconds: 480, active_duration_seconds: 402 }),
  sb({ id: 't_4ab36a11', phase: 'verify-blackbox', status: 'done', verdict: 'reject', last_outcome: 'changes_requested', title: '[verify-blackbox] Keyboard and theme acceptance run', ...gpt, parents: ['t_4ab36a0d'], pr: PR44, created_at: T(4500), started_at: T(4480), completed_at: T(3300), elapsed_seconds: 1180, active_duration_seconds: 960, summary: 'Collapsed workstream header is skipped by Tab.' }),
  sb({ id: 't_4ab36a14', phase: 'implement', status: 'blocked', block_kind: 'needs_input', block_reason: 'Should expanded/collapsed workstreams persist across app restarts?', last_outcome: null, title: '[implement] Fix round 1: focus order and callout contrast', parents: ['t_4ab36a11'], created_at: T(3200), started_at: T(3190), elapsed_seconds: 3190, active_duration_seconds: 212 }),
  meta({ id: 't_7d21c0e5', phase: 'define', status: 'done', title: '[define] Spec: additive /cards metadata fields', created_at: T(6200), started_at: T(6190), completed_at: T(5900), elapsed_seconds: 290, active_duration_seconds: 240 }),
  meta({ id: 't_7d21c0e6', phase: 'implement', status: 'done', title: '[implement] Add workstream index to kanban card query', parents: ['t_7d21c0e5'], pr: PR42, change: { forge: 'github', change_id: 42, url: PR42.url }, created_at: T(5800), started_at: T(5790), completed_at: T(5200), elapsed_seconds: 590, active_duration_seconds: 410 }),
  meta({ id: 't_a1b2c3d4', phase: 'implement', status: 'review', runs: 2, title: '[implement] Enrich /cards metadata in metrics.py', parents: ['t_7d21c0e5', 't_7d21c0e6'], pr: PR42, created_at: T(5100), started_at: T(1200), completed_at: null, elapsed_seconds: 412, active_duration_seconds: 185, summary: 'Added additive card fields and updated unit tests.', last_outcome: 'review_requested' }),
  meta({ id: 't_a1b2c3e0', phase: 'verify-diff', status: 'running', runs: 2, last_outcome: 'failed', last_error: 'Run 1 exited: GitHub API 502 while fetching the PR diff.', title: '[verify-diff] Re-check PR #42 after rework', ...gpt, parents: ['t_a1b2c3d4'], pr: PR42, created_at: T(700), started_at: T(220), elapsed_seconds: 700, active_duration_seconds: 96 }),
  meta({ id: 't_a1b2c3e1', phase: 'verify-blackbox', status: 'todo', last_outcome: null, title: '[verify-blackbox] API contract run for /cards', model: null, provider: null, parents: ['t_a1b2c3d4'], created_at: T(700), started_at: null, elapsed_seconds: 0, active_duration_seconds: 0 }),
  pillWs({ id: 't_39c1aa01', phase: 'define', status: 'done', title: '[define] Status pill counts spec', created_at: T(90000), started_at: T(89990), completed_at: T(89700), elapsed_seconds: 290, active_duration_seconds: 210 }),
  pillWs({ id: 't_39c1aa02', phase: 'design', status: 'done', title: '[design] Status pill states', created_at: T(89600), started_at: T(89590), completed_at: T(89000), elapsed_seconds: 590, active_duration_seconds: 380 }),
  pillWs({ id: 't_39c1aa03', phase: 'implement', status: 'done', pr: PR39, title: '[implement] Running/blocked counts in the status bar', created_at: T(88900), started_at: T(88890), completed_at: T(87000), elapsed_seconds: 1890, active_duration_seconds: 1220 }),
  pillWs({ id: 't_39c1aa04', phase: 'verify-diff', status: 'done', verdict: 'pass', pr: PR39, title: '[verify-diff] Review PR #39', created_at: T(86900), started_at: T(86890), completed_at: T(86500), elapsed_seconds: 390, active_duration_seconds: 330 }),
  pillWs({ id: 't_39c1aa05', phase: 'verify-blackbox', status: 'done', verdict: 'pass', pr: PR39, title: '[verify-blackbox] Status pill acceptance run', created_at: T(86900), started_at: T(86880), completed_at: T(86100), elapsed_seconds: 780, active_duration_seconds: 640 }),
]

// Multi-round fix loop (BB round 1 rejected, fix, BB round 2 passed) plus unsafe PR URLs and a null workstream.
const REC = 'tozes-factonio-recover'
const RECOVERY: Card[] = [
  card({ id: 't_r1', workstream: REC, phase: 'define', status: 'done', title: '[define] d', created_at: 100 }),
  card({ id: 't_r2', workstream: REC, phase: 'implement', status: 'done', title: '[implement] i', pr: PR42, created_at: 200 }),
  card({ id: 't_r3', workstream: REC, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify:diff] d', created_at: 300 }),
  card({ id: 't_r4', workstream: REC, phase: 'verify-blackbox', status: 'done', verdict: 'reject', last_outcome: 'changes_requested', title: '[verify:blackbox] round 1', created_at: 300 }),
  card({ id: 't_r5', workstream: REC, phase: 'implement', status: 'done', runs: 2, title: '[implement] fix round 1', created_at: 400 }),
  card({ id: 't_r6', workstream: REC, phase: 'verify-blackbox', status: 'done', verdict: 'pass', title: '[verify:blackbox] round 2', created_at: 500 }),
  card({ id: 't_u1', workstream: null, phase: 'other', status: 'triage', title: 'Loose card', pr: { repo: 'evil/x', number: 1, url: 'javascript:alert(1)' }, created_at: 600 }),
  card({ id: 't_u2', workstream: null, phase: 'implement', status: 'running', title: '[implement] http pr', pr: { repo: 'evil/y', number: 2, url: 'http://example.com/pull/2' }, created_at: 650 }),
]

// Superseded phase cards: each pipeline stage resolves from its latest card.
const SUP = 'tozes-factonio-sup-'
const supRound = (t: string, latest: Card): Card[] => [
  card({ id: `t_${t}1`, workstream: SUP + t, phase: 'define', status: 'done', title: '[define] d', created_at: 100 }),
  card({ id: `t_${t}2`, workstream: SUP + t, phase: 'implement', status: 'done', title: '[implement] i', created_at: 200 }),
  card({ id: `t_${t}3`, workstream: SUP + t, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify:diff] r1', created_at: 300 }),
  card({ id: `t_${t}4`, workstream: SUP + t, phase: 'verify-blackbox', status: 'done', verdict: 'reject', last_outcome: 'changes_requested', title: '[verify:blackbox] r1', created_at: 300 }),
  card({ id: `t_${t}5`, workstream: SUP + t, phase: 'verify-blackbox', title: '[verify:blackbox] r2', created_at: 500, ...latest }),
]
const SUPERSEDED: Card[] = [
  ...supRound('rq', { status: 'todo', last_outcome: null }),
  ...supRound('rr', { status: 'running', last_outcome: null }),
  ...supRound('rp', { status: 'done', verdict: 'pass' }),
  ...supRound('rj', { status: 'done', verdict: 'reject', last_outcome: 'changes_requested' }),
  // Same created_at: the deterministic id tie-break (t_tie9 > t_tie1) picks the running card.
  card({ id: 't_tie1', workstream: `${SUP}tie`, phase: 'verify-diff', status: 'done', verdict: 'reject', title: '[verify:diff] a', created_at: 700 }),
  card({ id: 't_tie9', workstream: `${SUP}tie`, phase: 'verify-diff', status: 'running', title: '[verify:diff] b', created_at: 700 }),
  card({ id: 't_ib1', workstream: `${SUP}ibr`, phase: 'implement', status: 'blocked', block_kind: 'needs_input', block_reason: 'q', title: '[implement] old', created_at: 200 }),
  card({ id: 't_ib2', workstream: `${SUP}ibr`, phase: 'implement', status: 'running', title: '[implement] new', created_at: 400 }),
  card({ id: 't_id1', workstream: `${SUP}ibd`, phase: 'implement', status: 'triage', title: '[implement] old', created_at: 200 }),
  card({ id: 't_id2', workstream: `${SUP}ibd`, phase: 'implement', status: 'done', title: '[implement] new', created_at: 400 }),
  card({ id: 't_ir1', workstream: `${SUP}irb`, phase: 'implement', status: 'done', title: '[implement] old', created_at: 200 }),
  card({ id: 't_ir2', workstream: `${SUP}irb`, phase: 'implement', status: 'blocked', block_kind: 'capability', block_reason: 'no access', title: '[implement] new', created_at: 400 }),
]

// Duration fallback: active=0 is a valid value; only null / missing falls back to wall time.
const DUR = 'tozes-factonio-dur'
const missingActive = (): Card => {
  const c = card({ id: 't_dm', workstream: DUR, phase: 'implement', status: 'running', title: '[implement] missing', created_at: 120, elapsed_seconds: 125 })
  Reflect.deleteProperty(c, 'active_duration_seconds')
  return c
}
const DURATION: Card[] = [
  card({ id: 't_dz', workstream: DUR, phase: 'implement', status: 'running', title: '[implement] zero', created_at: 100, active_duration_seconds: 0, elapsed_seconds: 3600 }),
  card({ id: 't_dn', workstream: DUR, phase: 'implement', status: 'running', title: '[implement] null', created_at: 110, active_duration_seconds: null, elapsed_seconds: 3600 }),
  missingActive(),
  card({ id: 't_dp', workstream: DUR, phase: 'implement', status: 'running', title: '[implement] positive', created_at: 130, active_duration_seconds: 65, elapsed_seconds: 3600 }),
]

// --- readers ------------------------------------------------------------------------------------

const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const cardsOk = (cards: Card[], extra: Record<string, unknown> = {}) => ok({ cards, ...extra })
const optText = (node: HostNode, pred: (n: HostNode) => boolean, read: (n: HostNode) => string = normText): string | null => {
  const hit = find(node, pred)
  return hit === null ? null : read(hit.node)
}
const prop = (n: HostNode, k: string): unknown => n.props[k]

function unitsOf(node: unknown) {
  return findAll(node, byCls('fc-sb-unit')).map(u => {
    const head = get(u.node, byCls('fc-sb-unit-head'), 'unit head')
    const git = find(head, byCls('fc-sb-git'))
    const hist = find(u.node, byAttr('data-action', 'toggle-history'))
    return {
      key: prop(u.node, 'data-unit'),
      state: prop(u.node, 'data-state'),
      open: prop(u.node, 'data-open'),
      head: normText(head),
      git: git === null ? null : [prop(git.node, 'data-git'), prop(git.node, 'data-tone')],
      flow: find(u.node, byCls('fc-vf'))?.node.props['aria-label'] ?? null,
      stage: find(u.node, byCls('fc-sb-detail'))?.node.props['data-stage'] ?? null,
      hist: hist === null ? null : { expanded: prop(hist.node, 'aria-expanded'), text: normText(hist.node) },
      cards: findAll(u.node, isCardNode).map(a => a.node.props['data-id']),
    }
  })
}

function frameOf(section: HostNode) {
  const f = find(section, byCls('fc-sb-frame'))
  if (f === null) return null
  const rows = findAll(f.node, byCls('fc-sb-lg-item')).map(r => `${normText(get(r.node, byCls('fc-sb-lg-name')))}:${String(prop(get(r.node, byAttr('data-action', 'toggle-card')), 'data-tone'))}`)
  return { attn: prop(f.node, 'data-attn') ?? null, rows }
}

function sectionsOf(tree: unknown) {
  return findAll(tree, n => n.type === 'section').map(h => ({
    label: prop(h.node, 'aria-label'),
    state: prop(h.node, 'data-state'),
    workstream: prop(h.node, 'data-workstream'),
    expanded: find(h.node, byAttr('data-action', 'toggle-ws'))?.node.props['aria-expanded'],
    frame: frameOf(h.node),
    units: unitsOf(h.node),
    cards: findAll(h.node, isCardNode).map(a => a.node.props['data-id']),
    // Collapsed Row 2 progress fraction; expanded workstreams fold Row 2 away (and no `Nu` chip remains).
    count: optText(h.node, byCls('fc-sb-ws-frac'), textContent),
    row2: find(h.node, byCls('fc-sb-ws-r2')) !== null || find(h.node, byCls('fc-sb-ws-count')) !== null,
    text: text(h.node).replace(/\s+/g, ' '),
  }))
}
type Section = ReturnType<typeof sectionsOf>[number]
const sectionOf = (tree: unknown, workstream: string): Section => must(sectionsOf(tree).find(s => s.workstream === workstream), `section ${workstream}`)

function pillsOf(node: unknown) {
  return Object.fromEntries(findAll(node, byCls('fc-sb-pill')).map(h => [String(prop(h.node, 'data-value')), {
    n: normText(get(h.node, byCls('fc-sb-pill-n'))),
    pressed: prop(h.node, 'aria-pressed'),
    hot: prop(h.node, 'data-hot') ?? null,
    dot: find(h.node, byCls('fc-sb-hot')) !== null,
    label: text(h.node).replace(/[–\d]+$/, '').trim(),
  }]))
}
type Pill = ReturnType<typeof pillsOf>[string]

const isHostNode = (v: unknown): v is HostNode => typeof v === 'object' && v !== null && 'props' in v
const childNodes = (n: HostNode): HostNode[] => [n.props['children']].flat(3).filter(isHostNode)

function headerOf(tree: unknown) {
  const head = find(tree, byCls('fc-sb-head'))
  if (head === null) return null
  const dash = find(head.node, byAttr('data-action', 'dashboard'))
  return {
    title: find(head.node, n => n.type === 'h2') === null ? null : 'present',
    rows: childNodes(head.node).map(r => r.props['className']),
    dashboard: dash === null ? null : { text: normText(dash.node), label: prop(dash.node, 'aria-label'), hideable: find(dash.node, byCls('fc-sb-dash-l')) !== null },
    scope: find(head.node, byAttr('aria-label', 'Scope')) === null ? null : 'present',
    phase: find(head.node, n => n.type === 'select') === null ? null : 'present',
    pills: pillsOf(head.node),
  }
}
const pillsIn = (tree: unknown): Record<string, Pill> => must(headerOf(tree), 'header').pills
const pillOf = (tree: unknown, v: string): Pill => must(pillsIn(tree)[v], `pill ${v}`)
const pillHit = (tree: unknown, v: string): Hit | null => find(tree, n => n.props['className'] === 'fc-sb-pill' && n.props['data-value'] === v)

function emptyOf(tree: unknown) {
  const e = find(tree, byCls('fc-sb-empty'))
  if (e === null) return null
  const b = find(e.node, n => n.type === 'button')
  return { title: normText(get(e.node, n => n.type === 'h3')), text: normText(e.node), cta: b === null ? null : normText(b.node) }
}

const art = (tree: unknown, id: string): HostNode => get(tree, n => n.type === 'article' && n.props['data-id'] === id, `card ${id}`)
const section = (tree: unknown, workstream: string): HostNode => get(tree, n => n.type === 'section' && n.props['data-workstream'] === workstream, `section ${workstream}`)
const drawerFields = (a: HostNode) => Object.fromEntries(findAll(get(a, n => n.type === 'dl'), n => n.type === 'dd').map(h => [String(prop(h.node, 'data-field')), normText(h.node)]))
const calloutsOf = (a: HostNode) => findAll(a, byCls('fc-sb-callout')).map(c => ({ tone: prop(c.node, 'data-tone'), kind: prop(c.node, 'data-kind'), role: prop(c.node, 'role'), text: normText(c.node) }))
const buttonLabels = (tree: unknown) => findAll(tree, n => n.type === 'button').map(h => text(h.node).trim())

function cardTop(a: HostNode) {
  const h4 = get(a, n => n.type === 'h4')
  return {
    attn: prop(a, 'data-attn'), top: normText(get(a, byCls('fc-sb-card-top'))), title: normText(h4),
    fullTitle: prop(h4, 'title'), dot: prop(get(a, byCls('fc-sb-dot')), 'data-status'),
  }
}

/** The unit-level PR link of the detail popover holding a spotlight card (its own chip is deduplicated). */
function detailPrLink(tree: unknown, id: string): Hit {
  const d = must(findAll(tree, byCls('fc-sb-detail')).find(h => find(h.node, n => n.type === 'article' && n.props['data-id'] === id) !== null), `detail of ${id}`)
  const hit = must(findAll(d.node, n => n.type === 'a').find(h => !h.anc.some(x => x.type === 'article')), 'detail PR link')
  return { node: hit.node, anc: [...d.anc, d.node, ...hit.anc] }
}

interface FakeOs { opened: string[]; clipboard: string[]; openExternal(u: string): Promise<boolean>; writeClipboard(t: string): Promise<boolean> }
function makeOs(): FakeOs {
  const os: FakeOs = {
    opened: [], clipboard: [],
    openExternal: u => { os.opened.push(u); return Promise.resolve(true) },
    writeClipboard: t => { os.clipboard.push(t); return Promise.resolve(true) },
  }
  return os
}

/** Swap a global (`window`, `navigator`) for one test; the returned function restores it. */
function patchGlobal(name: string, value: unknown): () => void {
  const prev = Object.getOwnPropertyDescriptor(globalThis, name)
  Object.defineProperty(globalThis, name, { value, configurable: true, writable: true })
  return () => {
    if (prev === undefined) Reflect.deleteProperty(globalThis, name)
    else Object.defineProperty(globalThis, name, prev)
  }
}

/** Records every cards / trail `useQuery` call (key, enabled, refetchInterval) and answers it. */
interface SeenQuery { key: readonly unknown[]; enabled: boolean; interval: unknown }
function recordingAnswer(seen: SeenQuery[], answer: (opts: UseQueryOptions<unknown>) => QueryResult): QueryAnswer {
  return opts => {
    seen.push({ key: opts.queryKey, enabled: opts.enabled !== false, interval: opts.refetchInterval })
    return answer(opts)
  }
}
const lastEnabled = (seen: readonly SeenQuery[]): SeenQuery | undefined => seen.filter(q => q.enabled).at(-1) ?? seen.at(-1)

const signal = new AbortController().signal
const cardQueries = (): RecordedQuery[] => env.queries.filter(q => q.key[1] === 'workstreams')
/** Run the enabled pane query functions (`/workstreams`, falling back to `/cards` on a legacy answer) (what the host would poll) and return the requested paths. */
async function enabledRests(m: Mounted): Promise<string[]> {
  m.rests.length = 0
  for (const q of cardQueries().filter(x => x.enabled)) await q.fn({ queryKey: q.key, signal })
  return m.rests.map(r => r.path)
}
/** Run every cards and trail query function, disabled ones included. */
async function forcedRests(m: Mounted): Promise<string[]> {
  m.rests.length = 0
  for (const q of env.queries.filter(x => x.key[1] === 'workstreams' || x.key[1] === 'workstream-cards' || x.key[1] === 'trail')) await q.fn({ queryKey: q.key, signal })
  return m.rests.map(r => r.path)
}

const SCOPE_ALL = (): Storage => makeStorage({ 'sidebar.scope': 'all' })
function mountCards(answer: QueryAnswer, opts: MountOptions = {}): Mounted {
  env.queryData = { cards: answer }
  return mountPane({ focused: 'sess_demo', ...opts })
}

afterEach(() => {
  env.queryData = {}
  env.focused = null
  env.notifications.length = 0
  env.navigations.length = 0
})

// --- registration & reveal ------------------------------------------------------------------------

const regById = (regs: readonly PluginContribution[], id: string): PluginContribution => must(regs.find(r => r.id === id), id)
const OLD_HOST = { ctx: { registerSettingsPage: undefined, storage: undefined, register: undefined } }

describe('right-sidebar tab registration and reveal', () => {
  test('registers a hideable right-sidebar tab docked beside Files, on new and older hosts', () => {
    const { regs } = registerPlugin()
    const pane = regById(regs, 'pane')
    expect([pane.title, pane.area, typeof pane.render]).toEqual(['Factonio', 'panes', 'function'])
    expect(pane.data).toEqual({ placement: 'right', width: '320px', collapsible: true, hideOnly: true, dock: { pane: 'files', pos: 'center', enforce: true } })
    expect(regs.map(r => r.id)).toContain('show-pane')
    const old = registerPlugin(OLD_HOST).regs.map(r => r.id)
    expect(old).toContain('pane')
    expect(old).toContain('show-pane')
  })

  test('the Show Factonio Sidebar palette command reveals the pane, or opens /factonio on older hosts', () => {
    const pal = regById(registerPlugin().regs, 'show-pane')
    const data = pal.data as { id: string; label: string; run: () => void }
    expect([pal.area, data.id, data.label, typeof data.run]).toEqual(['palette', 'factonio.showPane', 'Show Factonio Sidebar', 'function'])
    const reveals: unknown[] = []
    let restore = patchHost({ revealPane: (id: unknown) => { reveals.push(id) } })
    try {
      data.run()
    } finally { restore() }
    expect([reveals, env.navigations]).toEqual([['factonio:pane'], []])
    restore = patchHost({ revealPane: undefined })
    try {
      data.run()
    } finally { restore() }
    expect(env.navigations).toEqual(['/factonio'])
  })

  test('the status pill reveals the sidebar, falling back to /factonio', () => {
    const clickPill = () => {
      const m = mountArea('status-pill')
      fire(find(m.render(), n => n.type === 'button'))
    }
    const reveals: unknown[] = []
    let restore = patchHost({ revealPane: (id: unknown) => { reveals.push(id) } })
    try { clickPill() } finally { restore() }
    expect([reveals, env.navigations]).toEqual([['factonio:pane'], []])
    restore = patchHost({ revealPane: undefined })
    try { clickPill() } finally { restore() }
    expect([reveals, env.navigations]).toEqual([['factonio:pane'], ['/factonio']])
  })
})

describe('visibility-aware polling', () => {
  test('polls every 15 s while visible, pauses while hidden, and always polls on older hosts', () => {
    const seen: SeenQuery[] = []
    env.queryData = { cards: recordingAnswer(seen, () => cardsOk(CARDS)) }
    const calls: unknown[] = []
    let visible = true
    const atom = { get: () => visible, subscribe: () => () => undefined }
    let restore = patchHost({ paneVisibility: (id: unknown) => { calls.push(id); return atom } })
    try {
      const m = mountPane({ focused: 'sess_9c41e2' })
      m.render()
      expect(calls).toEqual(['factonio:pane'])
      expect(lastEnabled(seen)).toMatchObject({ enabled: true, interval: 15000 })
      visible = false
      m.render()
      expect(lastEnabled(seen)).toMatchObject({ enabled: true, interval: false })
    } finally { restore() }
    restore = patchHost({ paneVisibility: undefined })
    try {
      mountPane({ focused: 'sess_9c41e2' }).render()
      expect(lastEnabled(seen)).toMatchObject({ enabled: true, interval: 15000 })
    } finally { restore() }
  })
})

// --- scope ----------------------------------------------------------------------------------------

const scopeOf = (tree: unknown) => prop(get(tree, byCls('fc-sb')), 'data-scope')
const STALE_ERROR: QueryResult = { data: { cards: CARDS }, isLoading: false, isError: true, dataUpdatedAt: Date.now() }
const UNFOCUSED: readonly (readonly [string, string | null])[] = [['unfocused', null], ['blank', ''], ['whitespace', '  \t ']]

function expectCalmEmpty(tree: unknown): void {
  expect(sectionsOf(tree).length).toBe(0)
  expect(emptyOf(tree)?.title).toBe('No Factonio cards yet')
  expect([pillOf(tree, 'all').n, pillOf(tree, 'open').n]).toEqual(['0', '0'])
  expect(find(tree, byCls('fc-sb-progress'))).toBeNull()
  expect(findAll(tree, byCls('fc-sb-skel')).length).toBe(0)
}

describe('session scope', () => {
  test('a focused session reads only its own cards through one scoped query', async () => {
    const seen: SeenQuery[] = []
    const m = mountCards(recordingAnswer(seen, () => cardsOk(CARDS)), { storage: SCOPE_ALL(), focused: 'sess_9c41e2' })
    const tree = m.render()
    expect(scopeOf(tree)).toBe('thread')
    expect(lastEnabled(seen)?.key).toEqual(['factonio', 'workstreams', 'sess_9c41e2'])
    expect(seen.map(q => [q.key, q.enabled])).toEqual([[['factonio', 'workstreams', 'sess_9c41e2'], true]])
    expect(await enabledRests(m)).toEqual(['/workstreams?session_id=sess_9c41e2', '/cards?session_id=sess_9c41e2'])
  })

  for (const [name, focused] of UNFOCUSED) {
    test(`${name} focus: no request, no polling, no stale cards or banner, just the empty state`, async () => {
      // A disabled query must not surface stale host-cached cards or errors.
      const seen: SeenQuery[] = []
      const trail: SeenQuery[] = []
      env.queryData = { cards: recordingAnswer(seen, () => STALE_ERROR), trail: recordingAnswer(trail, () => ok({ decisions: [] })) }
      const m = mountPane({ storage: SCOPE_ALL(), focused })
      const tree = m.render()
      expect(scopeOf(tree)).toBe('thread')
      expect(seen.map(q => [q.key, q.enabled, q.interval])).toEqual([[['factonio', 'workstreams', '__unfocused__'], false, false]])
      expect(trail.slice(-1).map(q => q.interval)).toEqual([false])
      expectCalmEmpty(tree)
      expect(emptyOf(tree)?.cta).toBeNull()
      expect(find(tree, byCls('fc-sb-banner'))).toBeNull()
      expect(await enabledRests(m)).toEqual([])
      // Running every query fn directly, disabled ones included, never reaches `ctx.rest`.
      expect(await forcedRests(m)).toEqual([])
    })
  }

  test('a focused session without cards stays empty instead of widening to every session', async () => {
    const answer = (o: UseQueryOptions<unknown>) => (o.queryKey[2] === 'sess_e0e0e0' ? cardsOk([], { counts: {} }) : cardsOk(CARDS))
    const m = mountCards(answer, { storage: SCOPE_ALL(), focused: 'sess_e0e0e0' })
    const tree = m.render()
    expect(scopeOf(tree)).toBe('thread')
    expect(sectionsOf(tree).length).toBe(0)
    expect(emptyOf(tree)).toMatchObject({ title: 'No Factonio cards yet', cta: null })
    expect(await enabledRests(m)).toEqual(['/workstreams?session_id=sess_e0e0e0', '/cards?session_id=sess_e0e0e0'])
  })

  test('reserved characters in the session ID are URI-encoded', async () => {
    const seen: SeenQuery[] = []
    const m = mountCards(recordingAnswer(seen, () => cardsOk(CARDS)), { storage: SCOPE_ALL(), focused: 'sess a&b=c' })
    m.render()
    expect(lastEnabled(seen)?.key).toEqual(['factonio', 'workstreams', 'sess a&b=c'])
    expect(await enabledRests(m)).toEqual(['/workstreams?session_id=sess%20a%26b%3Dc', '/cards?session_id=sess%20a%26b%3Dc'])
  })

  test('a host without host.state reads as unfocused', async () => {
    const restore = patchHost({ state: undefined })
    try {
      const m = mountCards(STALE_ERROR, { storage: SCOPE_ALL() })
      const tree = m.render()
      expect(await forcedRests(m)).toEqual([])
      expectCalmEmpty(tree)
    } finally { restore() }
  })

  test('no cards in scope means no hot dot, even when payload counts claim unresolved attention', () => {
    const m = mountCards(cardsOk([], { counts: { unresolved_attention: 3, attention: 2 } }), { storage: SCOPE_ALL(), focused: 'sess_e0e0e0' })
    expect(pillOf(m.render(), 'open')).toMatchObject({ n: '0', hot: null, dot: false })
  })

  test('switching sessions in one mounted pane drops the previous workstreams at once', async () => {
    const answer = (o: UseQueryOptions<unknown>): QueryResult => {
      if (o.queryKey[2] === 'sess_9c41e2') return cardsOk(CARDS)
      if (o.queryKey[2] === 'sess_err') return { data: undefined, isLoading: false, isError: true, dataUpdatedAt: 0 }
      return cardsOk([], { counts: {} })
    }
    const m = mountCards(answer, { storage: SCOPE_ALL(), focused: 'sess_9c41e2' })
    expect(sectionsOf(m.render()).length).toBeGreaterThan(0)
    for (const focused of ['sess_e0e0e0', null, '', '   ', 'sess_err']) {
      env.focused = focused
      const tree = m.render()
      expectCalmEmpty(tree)
      const rests = await enabledRests(m)
      expect(rests).not.toContain('/cards')
      expect(rests.filter(r => !r.startsWith('/cards?session_id=') && !r.startsWith('/workstreams?session_id='))).toEqual([])
      if (focused === null) expect(rests).toEqual([])
      if (focused === 'sess_err') expect(find(tree, byCls('fc-sb-banner'))).not.toBeNull()
    }
  })

  test('invalid or retired persisted filters fall back to All', () => {
    const stored = [{ 'sidebar.scope': 'bogus', 'sidebar.status': 42, 'sidebar.phase': 'nope' }, { 'sidebar.status': 'attention' }]
    for (const init of stored) {
      const tree = mountCards(cardsOk(CARDS), { storage: makeStorage(init) }).render()
      expect([pillOf(tree, 'all').pressed, pillOf(tree, 'open').pressed]).toEqual(['true', 'false'])
    }
  })
})

// --- header & filters -----------------------------------------------------------------------------

const ALL_PILL = { n: '3', pressed: 'true', hot: null, dot: false, label: 'All' }
const workstreamsOf = (tree: unknown) => sectionsOf(tree).map(s => s.workstream)

describe('summary-mode pane (GET /workstreams)', () => {
  const ws = (workstream: string, state: string) => ({ workstream, state, mode: 'feature', card_count: 70, units: [], framing: { define: 'done', design: null } })
  const mountSummaries = (workstreams: unknown[], counts: Record<string, unknown>, status = 'all') => {
    env.queryData = { workstreams: ok({ workstreams, counts }), trail: ok({ decisions: [] }) }
    return mountPane({ storage: makeStorage({ 'sidebar.status': status }), focused: 'sess_9c41e2' }).render()
  }
  test('pills, hot dot and empty states come from the summaries, never from cards', () => {
    const done = [ws(SIDEBAR, 'completed'), ws(META, 'completed')]
    const tree = mountSummaries(done, { unresolved_attention: 2, total_cards: 140 }, 'open')
    expect([pillOf(tree, 'all').n, pillOf(tree, 'open').n, pillOf(tree, 'open').dot]).toEqual(['2', '0', true])
    expect(emptyOf(tree)).toEqual({ title: 'No active workstreams', text: 'No active workstreams Every workstream in this scope is complete (140 cards). Show all', cta: 'Show all' })
    expect(workstreamsOf(mountSummaries(done, {}))).toEqual([SIDEBAR, META])
    const none = mountSummaries([], { unresolved_attention: 4 })
    expect([emptyOf(none)?.title, pillOf(none, 'open').dot]).toEqual(['No Factonio cards yet', false])
  })
  test('the global /trail?limit=200 polls only for a legacy /cards payload: never while loading, in summary mode or unfocused', async () => {
    const globalTrail = () => env.queries.filter(q => q.key[1] === 'trail').map(q => [q.enabled, q.interval])
    mountSummaries([ws(SIDEBAR, 'active')], {})
    expect(globalTrail()).toEqual([[false, false]])
    env.queryData = { trail: ok({ decisions: [] }) }
    mountPane({ focused: 'sess_9c41e2' }).render()
    expect(globalTrail()).toEqual([[false, false]])
    env.queryData = { cards: cardsOk(CARDS), trail: ok({ decisions: [] }) }
    mountPane({ focused: null }).render()
    expect(globalTrail()).toEqual([[false, false]])
    const m = mountPane({ focused: 'sess_9c41e2' })
    m.render()
    expect(globalTrail()).toEqual([[true, 15000]])
    m.rests.length = 0
    const q = env.queries.find(x => x.key[1] === 'trail')!
    await q.fn({ queryKey: q.key, signal: new AbortController().signal })
    expect(m.rests.map(r => r.path)).toEqual(['/trail?limit=200'])
  })
  test('pre-rename summary rows (tenant, kind) still render; a present canonical workstream or mode wins', () => {
    const legacy = { tenant: META, state: 'active', kind: 'perf', card_count: 2, units: [], framing: { define: 'done', design: null } }
    const both = { ...ws(SIDEBAR, 'active'), tenant: 'ignored', kind: 'bug' }
    const tree = mountSummaries([legacy, both], {})
    expect(findAll(tree, n => n.type === 'section').map(h => [prop(h.node, 'data-workstream'), prop(h.node, 'data-mode') ?? null])).toEqual([[META, 'perf'], [SIDEBAR, null]])
  })
  test('a summary row with a non-string canonical workstream is dropped, never read as its tenant', () => {
    const row = (o: Record<string, unknown>) => ({ state: 'active', card_count: 1, units: [], framing: { define: 'done', design: null }, repo: 'owner/name', ...o })
    const tree = mountSummaries([row({ workstream: 7, tenant: 'acme' }), row({ workstream: null, tenant: 'acme' }), row({ tenant: 'acme' })], {})
    expect(workstreamsOf(tree)).toEqual(['acme'])
  })
})

describe('malformed canonical workstream cards (GET /cards)', () => {
  test('a non-string workstream reads as ungrouped without crashing; a tenant-only card still groups under its tenant', () => {
    const repoPr = { repo: 'owner/name', number: 1, url: 'https://github.com/owner/name/pull/1' }
    const rows = [
      card({ id: 'c1', workstream: 7, tenant: 'acme', status: 'running', phase: 'implement', title: '[implement] a', pr: repoPr, created_at: 100 }),
      card({ id: 'c2', tenant: 'acme', status: 'running', phase: 'implement', title: '[implement] b', pr: repoPr, created_at: 200 }),
    ]
    let tree: unknown = null
    expect(() => { tree = mountCards(cardsOk(rows), { focused: 'sess_9c41e2' }).render() }).not.toThrow()
    // c1 alone would never form an ungrouped section if it fell back to `acme`, or a `7` one if kept raw.
    expect(workstreamsOf(tree).sort()).toEqual(['', 'acme'])
  })
})

describe('header and All / Active filters', () => {
  test('one compact bar: All / Active workstream counts, a hot dot and the Dashboard button', () => {
    const m = mountCards(cardsOk(CARDS), { focused: 'sess_9c41e2' })
    const tree = m.render()
    const h = must(headerOf(tree), 'header')
    // No Factonio heading, no scope toggle, no phase select, no status tiles.
    expect([h.title, h.scope, h.phase]).toEqual([null, null, null])
    expect(h.rows).toEqual(['fc-sb-filters', 'fc-sb-btn fc-sb-dash'])
    expect(h.dashboard).toEqual({ text: 'Dashboard ↗', label: 'Open the Factonio dashboard', hideable: true })
    // The amber dot marks unresolved attention, orthogonal to selection.
    expect(h.pills).toEqual({ all: ALL_PILL, open: { n: '2', pressed: 'false', hot: 'true', dot: true, label: 'Active' } })
    fire(find(tree, byAttr('data-action', 'dashboard')))
    expect(env.navigations).toEqual(['/factonio'])
  })

  test('Active hides completed workstreams and persists via ctx.storage; All restores them', () => {
    const storage = makeStorage()
    const sets: unknown[] = []
    const set = storage.set
    storage.set = (k, v) => { sets.push([k, v]); set(k, v) }
    env.queryData = { cards: cardsOk(CARDS) }
    let m = mountPane({ storage, focused: 'sess_9c41e2' })
    fire(pillHit(m.render(), 'open'))
    let tree = m.render()
    expect(pillOf(tree, 'open')).toEqual({ n: '2', pressed: 'true', hot: 'true', dot: true, label: 'Active' })
    expect(sectionsOf(tree).map(s => ({ workstream: s.workstream, units: s.units.map(u => u.key) }))).toEqual([
      { workstream: META, units: ['pr:tozes/factonio#42'] }, { workstream: SIDEBAR, units: ['pr:tozes/factonio#44'] },
    ])
    expect(sets).toEqual([['sidebar.status', 'open']])
    m = mountPane({ storage, focused: 'sess_9c41e2' })
    tree = m.render()
    expect(pillOf(tree, 'open').pressed).toBe('true')
    expect(workstreamsOf(tree)).toEqual([META, SIDEBAR])
    fire(pillHit(tree, 'all'))
    tree = m.render()
    expect(workstreamsOf(tree)).toEqual([META, SIDEBAR, PILL])
    expect(storage.data['sidebar.status']).toBe('all')
  })

  test('an older host without ctx.storage still filters in memory', () => {
    const m = mountCards(cardsOk(CARDS), { ctx: { storage: undefined } })
    fire(pillHit(m.render(), 'open'))
    expect(pillOf(m.render(), 'open').pressed).toBe('true')
  })

  test('the Active hot dot follows counts.unresolved_attention over the local count, both ways', () => {
    expect(pillOf(mountCards(cardsOk(CARDS, { counts: { unresolved_attention: 0 } })).render(), 'open')).toMatchObject({ hot: null, dot: false })
    const done = CARDS.filter(c => c['workstream'] === PILL)
    expect(pillOf(mountCards(cardsOk(done, { counts: { unresolved_attention: 4 } })).render(), 'open')).toMatchObject({ n: '0', hot: 'true', dot: true })
  })

  test('Active with every workstream complete shows a filter-mismatch empty state with Show all', () => {
    const m = mountCards(cardsOk(CARDS.filter(c => c['workstream'] === PILL)), { storage: makeStorage({ 'sidebar.status': 'open' }) })
    let tree = m.render()
    const empty = must(emptyOf(tree), 'empty state')
    expect([empty.title, empty.cta]).toEqual(['No active workstreams', 'Show all'])
    expect(empty.text).toContain('Every workstream in this scope is complete (5 cards).')
    expect(sectionsOf(tree).length).toBe(0)
    expect(pillOf(tree, 'open').n).toBe('0')
    expectHeader(tree)
    fire(find(tree, n => n.type === 'button' && text(n).trim() === 'Show all'))
    tree = m.render()
    expect(sectionsOf(tree).length).toBe(1)
    expect(pillOf(tree, 'all').pressed).toBe('true')
  })
})

// --- empty, loading & error states ----------------------------------------------------------------

function expectHeader(tree: unknown): void {
  const h = must(headerOf(tree), 'header')
  expect(h.title).toBeNull()
  expect(h.dashboard?.label).toBe('Open the Factonio dashboard')
  expect(Object.keys(h.pills).sort()).toEqual(['all', 'open'])
  expect([h.pills['all']?.label, h.pills['open']?.label]).toEqual(['All', 'Active'])
}

describe('empty, loading and error states', () => {
  test('a focused session with zero cards stays scoped and shows the calm empty state', () => {
    const seen: SeenQuery[] = []
    const tree = mountCards(recordingAnswer(seen, () => cardsOk([], { counts: {} })), { focused: 'sess_e0e0e0' }).render()
    expectHeader(tree)
    expect(lastEnabled(seen)?.key).toEqual(['factonio', 'workstreams', 'sess_e0e0e0'])
    const empty = must(emptyOf(tree), 'empty state')
    expect([empty.title, empty.cta]).toEqual(['No Factonio cards yet', null])
    expect(empty.text).toContain('Workstreams started in this session appear here.')
    const all = mountCards(cardsOk([])).render()
    expectHeader(all)
    expect(emptyOf(all)).toMatchObject({ title: 'No Factonio cards yet', cta: null })
  })

  test('loading shows a progress bar, three skeletons and dashes in place of counts', () => {
    const tree = mountCards({ data: undefined, isLoading: true, isError: false }, { focused: 'sess_9c41e2' }).render()
    expectHeader(tree)
    expect(find(tree, n => n.props['className'] === 'fc-sb-progress' && n.props['role'] === 'progressbar')).not.toBeNull()
    expect(prop(get(tree, byCls('fc-sb-body')), 'aria-busy')).toBe('true')
    expect(findAll(tree, byCls('fc-sb-skel')).length).toBe(3)
    expect([pillOf(tree, 'all').n, pillOf(tree, 'open').n]).toEqual(['–', '–'])
  })

  test('a refresh error keeps stale workstreams under a status banner; with no data, the empty state', () => {
    const stale = mountCards({ data: { cards: CARDS }, isLoading: false, isError: true, dataUpdatedAt: Date.now() - 2 * 60000 }, { focused: 'sess_9c41e2' }).render()
    expectHeader(stale)
    const banner = get(stale, byCls('fc-sb-banner'))
    expect(prop(banner, 'role')).toBe('status')
    expect(text(banner)).toContain('Couldn’t refresh cards')
    expect(text(banner)).toContain('2 min ago')
    expect(sectionsOf(stale).length).toBe(3)
    expect(find(stale, byCls('fc-sb-progress'))).toBeNull()
    const none = mountCards({ data: undefined, isLoading: false, isError: true }).render()
    expectHeader(none)
    expect(text(get(none, byCls('fc-sb-banner')))).toContain('Couldn’t refresh cards')
    expect(emptyOf(none)?.title).toBe('No Factonio cards yet')
  })
})

// --- workstreams, spine & round history -----------------------------------------------------------

const U42 = 'pr:tozes/factonio#42'
const U44 = 'pr:tozes/factonio#44'
const populated = (opts: MountOptions = {}): { m: Mounted; tree: unknown } => {
  const m = mountCards(cardsOk(CARDS), { focused: 'sess_9c41e2', ...opts })
  return { m, tree: selectStage(m, m.render(), U44, 'build') }
}
const metaUnit = (tree: unknown) => must(unitsOf(section(tree, META))[0], 'meta unit')

describe('workstreams and delivery units', () => {
  test('group by workstream newest first, whatever the state, with one delivery unit each', () => {
    const secs = sectionsOf(populated().tree)
    expect(secs.map(s => s.label)).toEqual([
      'enrich-cards-metadata workstream, active', 'improve-factonio-sidebar workstream, attention', 'statusbar-pill-counts workstream, completed',
    ])
    const [s1, s0] = [must(secs[0]), must(secs[1])]
    // Shared framing ledger: flat inline rows above the units, Define plus Design (never a skipped Design).
    expect(s0.frame).toEqual({ attn: null, rows: ['Design:ok', 'Define:ok'] })
    expect(s1.frame).toEqual({ attn: null, rows: ['Define:ok'] })
    expect(secs.map(s => [s.expanded, s.row2, s.count])).toEqual([['true', false, null], ['true', false, null], ['false', true, '1/1 unit']])
    const u44 = must(s0.units[0])
    expect([u44.key, u44.state, u44.open]).toEqual([U44, 'needs_input', 'true'])
    // Expanded header: title, then the Git icon + ref; one Sentence case badge, no retry counter.
    expect(u44.head).toBe('Tabbed sidebar pane with scope, status and phase filters #44 Needs reply')
    expect(u44.git).toEqual(['pr', 'warn'])
    // The fix-round card joins PR #44 through its parent link; Code / Behavior reset to pending.
    expect(u44.flow).toBe('Pipeline: Build Needs reply; Mechanical Verification Queued; Code Check Queued; Behavior Check Queued; Merge Gate Waiting; Retry 1')
    // Nothing auto-opens: `populated` clicks PR #44's Build stage (its needs-input card) open.
    expect([u44.stage, u44.cards]).toEqual(['build', ['t_4ab36a14']])
    const u42 = must(s1.units[0])
    expect([u42.key, u42.state, u42.git]).toEqual([U42, 'running', ['pr', 'run']])
    expect(u42.flow).toBe('Pipeline: Build Queued; Mechanical Verification Queued; Code Check Running; Behavior Check Queued; Merge Gate Waiting; Retry 1')
    // A running unit stays calm: no detail strip until a stage is clicked.
    expect([u42.stage, u42.cards]).toEqual([null, []])
    expect(s0.text).not.toContain('/6 done')
    // Inline framing ledger rows (newest first: Design, Define) lead each section's cards.
    expect([s0.cards, s1.cards]).toEqual([['t_4ab36a0b', 't_4ab36a09', 't_4ab36a14'], ['t_7d21c0e5']])
  })

  test('a completed workstream is collapsed by default and expands to a folded merged unit', () => {
    const { m, tree } = populated()
    const done = must(sectionsOf(tree)[2])
    expect([done.expanded, done.cards, done.units, done.count]).toEqual(['false', [], [], '1/1 unit'])
    fire(find(section(tree, PILL), byAttr('data-action', 'toggle-ws')))
    const exp = sectionOf(m.render(), PILL)
    expect(exp.expanded).toBe('true')
    expect(exp.frame).toEqual({ attn: null, rows: ['Design:ok', 'Define:ok'] })
    // A cleanly completed unit folds to one line: Git icon, ref, title and its green badge.
    expect(exp.units).toEqual([{ key: 'pr:tozes/factonio#39', state: 'done', open: 'false', head: 'Running/blocked counts in the status bar #39 Passed', git: ['pr', 'ok'], flow: null, stage: null, hist: null, cards: [] }])
    expect(exp.cards).toEqual(['t_39c1aa02', 't_39c1aa01'])
  })

  test('spine stages open one contextual detail strip; reselecting or Close dismisses it', () => {
    const { m } = populated()
    let tree = selectStage(m, m.render(), U42, 'code')
    const codeBtn = get(section(tree, META), n => n.props['data-stage'] === 'code' && n.props['data-action'] === 'select-stage')
    expect(prop(codeBtn, 'aria-pressed')).toBe('true')
    expect(normText(get(section(tree, META), byCls('fc-sb-detail-h')))).toBe('Code Check · Running')
    expect([metaUnit(tree).stage, metaUnit(tree).cards]).toEqual(['code', ['t_a1b2c3e0']])
    fire(find(section(tree, META), n => n.props['data-stage'] === 'code' && n.props['data-action'] === 'select-stage'))
    tree = m.render()
    expect(metaUnit(tree).stage).toBeNull()
    tree = selectStage(m, tree, U42, 'build')
    expect([metaUnit(tree).stage, metaUnit(tree).cards]).toEqual(['build', ['t_a1b2c3d4']])
    fire(find(section(tree, META), byAttr('data-action', 'close-detail')))
    expect(metaUnit(m.render()).stage).toBeNull()
  })

  test('the Retry chip opens round history: struck superseded rows that expand into full cards', () => {
    const { m } = populated()
    let tree = selectStage(m, m.render(), U44, 'history')
    // The single home of the retry count: the `↻ n` chip on Build opens round history.
    expect(normText(get(section(tree, SIDEBAR), byAttr('data-action', 'select-retry')))).toBe('↻ 1')
    const after = sectionOf(tree, SIDEBAR)
    expect(after.units[0]?.stage).toBe('history')
    expect(after.units[0]?.hist).toEqual({ expanded: 'true', text: 'Round history · 1 retry' })
    expect(after.cards).toEqual(['t_4ab36a0b', 't_4ab36a09', 't_4ab36a11', 't_4ab36a10', 't_4ab36a0d'])
    const groups = findAll(section(tree, SIDEBAR), byCls('fc-sb-rgroup')).map(g => ({
      round: normText(get(g.node, n => n.type === 'h4')),
      rows: findAll(g.node, byCls('fc-sb-hrow')).map(r => ({
        id: prop(r.node, 'data-id'), superseded: prop(r.node, 'data-superseded') ?? null, text: normText(r.node),
        icon: prop(get(r.node, n => n.type === 'svg' || n.props['className'] === 'fc-sb-dot'), 'className'),
      })),
    }))
    expect(groups.map(g => g.round)).toEqual(['Round 1'])
    const rows = must(groups[0]).rows
    expect(rows.map(r => r.id)).toEqual(['t_4ab36a11', 't_4ab36a10', 't_4ab36a0d'])
    // Superseded reject: struck row with a muted X stroke icon, never the pending ring.
    expect(rows[0]).toMatchObject({ superseded: 'true', icon: 'fc-sb-i fc-sb-i--sup', text: 'BEHAVIOR Rejected Keyboard and theme acceptance run 16m 0s' })
    expect(rows.slice(1).map(r => r.icon)).toEqual(['fc-sb-dot', 'fc-sb-dot'])
    const row = get(section(tree, SIDEBAR), n => n.props['className'] === 'fc-sb-hrow' && n.props['data-id'] === 't_4ab36a11')
    fire(find(row, byAttr('data-action', 'open-history-card')))
    tree = m.render()
    const full = art(section(tree, SIDEBAR), 't_4ab36a11')
    expect([prop(full, 'data-open'), find(full, n => n.type === 'dl') !== null]).toEqual(['true', true])
    fire(find(full, byAttr('data-action', 'toggle-card')))
    tree = m.render()
    expect(find(section(tree, SIDEBAR), n => n.props['className'] === 'fc-sb-hrow' && n.props['data-id'] === 't_4ab36a11')).not.toBeNull()
  })

  test('multi-round recovery partitions structurally; Ungrouped cards never link non-https PRs', () => {
    const m = mountCards(cardsOk(RECOVERY))
    let tree = m.render()
    // Its Build-only (pre-verify Queued) units keep the all-done recovery workstream active.
    expect(sectionsOf(tree).map(s => s.label)).toEqual(['Ungrouped workstream, attention', 'recover workstream, active'])
    expect(pillOf(tree, 'open').hot).toBe('true')
    tree = revealCard(m, revealCard(m, tree, 't_u1'), 't_u2')
    const ungrouped = section(tree, '')
    expect(findAll(ungrouped, byCls('fc-sb-callout')).map(c => normText(c.node))).toEqual(['Triage Waiting for triage'])
    expect(findAll(ungrouped, n => n.type === 'a').map(h => prop(h.node, 'href'))).toEqual([])
    expect(unitsOf(ungrouped).map(u => [u.key, u.head, u.git])).toEqual([['pr:evil/y#2', 'http pr #2 Building', ['pr', 'run']]])
    // Targetless legacy cards: PR #42, the unlinked verify lanes and a pre-PR fix-round card; the
    // round-1 reject is superseded by the newer behavior pass.
    const rec = sectionOf(tree, REC)
    // Build-only units (no verification cards in their round) await verify: Queued, never Passed.
    expect(rec.units.map(u => [u.key, u.state])).toEqual([['card:t_r5', 'queued'], ['unlinked', 'done'], ['pr:tozes/factonio#42', 'queued']])
    expect([rec.expanded, rec.row2, rec.count]).toEqual(['true', false, null])
    fire(find(section(tree, REC), byAttr('data-action', 'toggle-ws')))
    expect(sectionOf(m.render(), REC).count).toBe('1/3 units')
  })

  describe('superseded phase cards', () => {
    const read = () => {
      const m = mountCards(cardsOk(SUPERSEDED))
      const tree = expandDisclosures(m, m.render())
      return Object.fromEntries(sectionsOf(tree).map(s => [String(s.workstream).slice(SUP.length), { state: s.state, units: s.units.map(u => ({ state: u.state, flow: String(u.flow) })) }]))
    }
    const flowOf = (sup: ReturnType<typeof read>, ws: string, i: number) => must(sup[ws]?.units[i], `${ws} unit ${i}`).flow

    test('each verify stage resolves from its newest card; only an unresolved latest reject needs attention', () => {
      const sup = read()
      const flow = (bb: string) => `Pipeline: Build Queued; Mechanical Verification Queued; Code Check Passed; Behavior Check ${bb}; Merge Gate Waiting`
      expect(['rq', 'rr', 'rp', 'rj'].map(k => flowOf(sup, k, 0))).toEqual([flow('Queued'), flow('Running'), flow('Passed'), flow('Rejected')])
      // rp's resolved reject is not attention; its targetless Build-only unit (Queued) keeps it active.
      expect(['rq', 'rr', 'rp', 'rj'].map(k => sup[k]?.state)).toEqual(['active', 'active', 'active', 'attention'])
      expect(flowOf(sup, 'tie', 0)).toContain('Code Check Running')
    })

    test('unlinked pre-PR implement cards are separate lanes, each showing its own state', () => {
      const sup = read()
      expect(sup['ibr']?.units.map(u => u.state)).toEqual(['running', 'needs_input'])
      expect(flowOf(sup, 'ibr', 0)).toContain('Build Running')
      expect(flowOf(sup, 'ibd', 0)).toContain('Build Done')
      expect(flowOf(sup, 'irb', 0)).toContain('Build Blocked')
    })
  })

  test('a zero active duration is never replaced by wall time, on card rows and the Build stage', () => {
    const m = mountCards(cardsOk(DURATION))
    let tree = m.render()
    for (const id of ['t_dz', 't_dn', 't_dm', 't_dp']) tree = selectStage(m, tree, `card:${id}`, 'build')
    const durs = Object.fromEntries(findAll(tree, n => n.type === 'article').map(h => {
      const d = get(h.node, byCls('fc-sb-dur'))
      return [String(prop(h.node, 'data-id')), { text: text(d).trim(), title: prop(d, 'title') }]
    }))
    expect(durs['t_dz']).toEqual({ text: '0s', title: 'Active 0s · Wall 1h 0m' })
    expect([durs['t_dn']?.text, durs['t_dm']?.text, durs['t_dp']?.text]).toEqual(['1h 0m', '2m 5s', '1m 5s'])
    const build = Object.fromEntries(findAll(tree, byCls('fc-sb-unit')).map(h => [String(prop(h.node, 'data-unit')), normText(get(h.node, byAttr('data-node', 'build')))]))
    expect(build).toEqual({ 'card:t_dz': 'Build 0s Running', 'card:t_dn': 'Build 1h 0m Running', 'card:t_dm': 'Build 2m 5s Running', 'card:t_dp': 'Build 1m 5s Running' })
  })
})

// --- cards, drawers, PR links & Copy card ID ------------------------------------------------------

describe('card rows and callouts', () => {
  test('needs-input rows read amber with a phase label, callouts carry kind and tone, no mutating buttons', () => {
    const { m, tree: first } = populated()
    // `Round history · N retries` is a disclosure label, not a mutating action.
    expect(buttonLabels(first).filter(l => /unblock|retry|delete|cancel/i.test(l) && !/^Round history · /.test(l))).toEqual([])
    // The round-1 black-box reject is superseded by PR #44's fix round: round history only.
    expect(find(first, n => n.type === 'article' && n.props['data-id'] === 't_4ab36a11')).toBeNull()
    // ...and its paused Retry round (needs input) never offers the owner Countersign.
    const bb = get(unitByKey(selectStage(m, first, U44, 'behavior'), U44), byCls('fc-sb-detail'))
    expect([bb.props['data-stage'], find(bb, byAttr('data-action', 'countersign-open'))]).toEqual(['behavior', null])
    // blocked + needs_input: amber dot and tint, never the red reject / blocked treatment.
    const ask = art(first, 't_4ab36a14')
    expect(cardTop(ask)).toEqual({ attn: 'warn', dot: 'needs_input', top: 'build Retry 1 3m 32s', title: 'Fix round 1: focus order and callout contrast', fullTitle: '[implement] Fix round 1: focus order and callout contrast' })
    const askCallout = must(calloutsOf(ask)[0])
    expect([askCallout.tone, askCallout.kind, askCallout.role]).toEqual(['warn', 'needs input', 'note'])
    expect(askCallout.text).toContain('persist across app restarts')
    let tree = selectStage(m, first, U42, 'code')
    expect(calloutsOf(art(tree, 't_a1b2c3e0'))[0]?.kind).toBe('error')
    tree = selectStage(m, tree, U42, 'build')
    const rework = art(tree, 't_a1b2c3d4')
    expect(cardTop(rework).top).toContain('2 runs')
    expect(cardTop(rework).top).toContain('Retry 1')
    expect(cardTop(rework).top).not.toContain('rework')
    expect(calloutsOf(rework)).toEqual([])
  })
})

describe('Reply in chat button', () => {
  test('appears only on needs-input cards, in amber, and replying never toggles the card', async () => {
    const inserted: unknown[][] = []
    const insertText = (sid: unknown, t: unknown, opts: unknown) => { inserted.push([sid, String(t).slice(0, 40), opts]); return Promise.resolve(true) }
    const never = () => { throw new Error('Reply in chat must never submit') }
    const restore = patchHost({ composer: { insertText, focus: () => undefined, submit: never } })
    try {
      const { m, tree: first } = populated({ storage: SCOPE_ALL(), ctx: { os: makeOs() } })
      const hits = findAll(first, byAttr('data-action', 'reply-in-chat'))
      expect(hits.map(h => ({ card: must(h.anc.find(a => a.type === 'article')).props['data-id'], cls: h.node.props['className'], text: normText(h.node) })))
        .toEqual([{ card: 't_4ab36a14', cls: 'fc-sb-btn fc-sb-btn--warn', text: 'Reply in chat' }])
      const ev = fire(must(hits[0]))
      const results = await Promise.all(ev.results)
      const tree = m.render()
      expect([ev.stopped, results]).toEqual([true, ['composer']])
      expect([inserted[0]?.[0], inserted[0]?.[2]]).toEqual([null, { mode: 'block' }])
      expect(prop(art(tree, 't_4ab36a14'), 'data-open')).toBe('false')
    } finally { restore() }
  })
})

describe('card detail drawer', () => {
  test('clicking the card opens its drawer; clicks inside keep it open; the chevron collapses it', () => {
    const { m } = populated()
    let tree = revealCard(m, m.render(), 't_a1b2c3d4')
    fire(find(art(tree, 't_a1b2c3d4'), n => n.type === 'h4'))
    tree = m.render()
    const a = art(tree, 't_a1b2c3d4')
    const toggle = get(a, byAttr('data-action', 'toggle-card'))
    const dl = get(a, n => n.type === 'dl')
    expect([prop(a, 'data-open'), prop(toggle, 'aria-expanded')]).toEqual(['true', 'true'])
    expect(prop(toggle, 'aria-controls')).toBe(prop(dl, 'id'))
    const f = drawerFields(a)
    expect([f['model'], f['active'], f['wall'], f['completed'], f['parents'], f['outcome']])
      .toEqual(['anthropic/claude-sonnet-4-5', '3m 5s', '6m 52s', '—', 't_7d21c0e5 t_7d21c0e6', 'review requested'])
    expect(f['runs']).toContain('Retried · 2 runs')
    expect(f['created']).not.toBe('—')
    expect(f['summary']).toContain('Added additive card fields')
    // The drawer carries the rework tag when open.
    expect(text(get(a, byCls('fc-sb-card-top')))).not.toContain('rework')
    fire(find(a, n => n.type === 'dd'))
    tree = m.render()
    expect(prop(art(tree, 't_a1b2c3d4'), 'data-open')).toBe('true')
    const chev = fire(find(art(tree, 't_a1b2c3d4'), byAttr('data-action', 'toggle-card')))
    tree = m.render()
    expect([prop(art(tree, 't_a1b2c3d4'), 'data-open'), chev.stopped]).toEqual(['false', true])
  })

  test('a blocked card drawer lists its parents and runs', () => {
    const { m } = populated()
    let tree = revealCard(m, m.render(), 't_4ab36a14')
    fire(find(art(tree, 't_4ab36a14'), byAttr('data-action', 'toggle-card')))
    tree = m.render()
    const f = drawerFields(art(tree, 't_4ab36a14'))
    expect([f['parents'], f['runs']]).toEqual(['t_4ab36a11', '1'])
  })
})

describe('PR links', () => {
  test('open https PRs through ctx.os.openExternal without toggling the card', async () => {
    const os = makeOs()
    const opens: unknown[][] = []
    const restore = patchGlobal('window', { open: (...a: unknown[]) => { opens.push(a) } })
    try {
      const { m } = populated({ ctx: { os } })
      let tree = revealCard(m, m.render(), 't_a1b2c3e0')
      const link = detailPrLink(tree, 't_a1b2c3e0')
      // A spotlight card on its unit's own PR drops its chip; the detail popover links it once.
      expect(find(art(tree, 't_a1b2c3e0'), n => n.type === 'a')).toBeNull()
      expect([prop(link.node, 'href'), prop(link.node, 'rel'), text(link.node).trim()]).toEqual(['https://github.com/tozes/factonio/pull/42', 'noopener noreferrer', '#42'])
      const ev = fire(link)
      await tick()
      tree = m.render()
      expect([ev.stopped, ev.prevented]).toEqual([true, true])
      expect(os.opened).toEqual(['https://github.com/tozes/factonio/pull/42'])
      expect(prop(art(tree, 't_a1b2c3e0'), 'data-open')).toBe('false')
      expect(opens).toEqual([])
    } finally { restore() }
  })

  test('fall back to window.open without ctx.os or when openExternal returns false', async () => {
    const opens: unknown[][] = []
    const restore = patchGlobal('window', { open: (...a: unknown[]) => { opens.push(a) } })
    try {
      for (const ctx of [{}, { os: { openExternal: () => Promise.resolve(false), writeClipboard: () => Promise.resolve(false) } }]) {
        const { m } = populated({ ctx })
        fire(detailPrLink(revealCard(m, m.render(), 't_a1b2c3e0'), 't_a1b2c3e0'))
        await tick()
        await tick()
      }
      const url = 'https://github.com/tozes/factonio/pull/42'
      expect(opens).toEqual([[url, '_blank', 'noopener,noreferrer'], [url, '_blank', 'noopener,noreferrer']])
    } finally { restore() }
  })
})

async function copyFromDrawer(m: Mounted, id: string): Promise<{ stopped: boolean; tree: unknown }> {
  let tree = revealCard(m, m.render(), id)
  fire(find(art(tree, id), byAttr('data-action', 'toggle-card')))
  tree = m.render()
  const cp = fire(find(art(tree, id), byAttr('data-action', 'copy-id')))
  await Promise.all(cp.results)
  await tick()
  return { stopped: cp.stopped, tree: m.render() }
}

describe('Copy card ID', () => {
  test('lives only in the open drawer, copies via ctx.os and notifies without collapsing the card', async () => {
    const os = makeOs()
    const { m } = populated({ ctx: { os } })
    const before = revealCard(m, m.render(), 't_a1b2c3e0')
    // Collapsed card faces carry neither the raw t_* id nor a Copy-ID button.
    const collapsed = findAll(before, n => n.type === 'article' && n.props['data-open'] === 'false')
    expect(collapsed.length).toBeGreaterThan(0)
    for (const h of collapsed) {
      const id = String(prop(h.node, 'data-id'))
      expect([id, find(h.node, byAttr('data-action', 'copy-id')) !== null, text(h.node).includes(id)]).toEqual([id, false, false])
    }
    const { stopped, tree } = await copyFromDrawer(m, 't_a1b2c3e0')
    const a = art(tree, 't_a1b2c3e0')
    expect(stopped).toBe(true)
    expect(os.clipboard).toEqual(['t_a1b2c3e0'])
    expect(env.notifications).toEqual([{ kind: 'info', message: 'Copied card ID' }])
    expect(prop(a, 'data-open')).toBe('true')
    expect(prop(get(a, byAttr('data-action', 'copy-id')), 'aria-label')).toBe('Copy card ID t_a1b2c3e0')
    expect(normText(get(a, n => n.type === 'dd' && n.props['data-field'] === 'card-id'))).toBe('t_a1b2c3e0 Copy')
  })

  test('falls back to navigator.clipboard without ctx.os, and reports a failed copy', async () => {
    const written: string[] = []
    let restore = patchGlobal('navigator', { clipboard: { writeText: (t: string) => { written.push(t); return Promise.resolve() } } })
    try {
      await copyFromDrawer(populated().m, 't_a1b2c3e0')
    } finally { restore() }
    expect(written).toEqual(['t_a1b2c3e0'])
    expect(env.notifications).toEqual([{ kind: 'info', message: 'Copied card ID' }])
    env.notifications.length = 0
    restore = patchGlobal('navigator', {})
    try {
      const failOs = { openExternal: () => Promise.resolve(false), writeClipboard: () => Promise.resolve(false) }
      await copyFromDrawer(populated({ ctx: { os: failOs } }).m, 't_a1b2c3e0')
    } finally { restore() }
    expect(env.notifications).toEqual([{ kind: 'error', message: 'Failed to copy card ID' }])
  })
})

// --- control-plane strips: Ready to publish, Re-evaluate, Publish modal -------------------------------

const SHA = 'a'.repeat(40)
const PUBT = 'omnim-ai-factonio-local-publish'
const DEST = 'omnim-ai-factonio-design-review'
const LT = { repo: 'omnim-ai/factonio', branch: 'feat/x', base_branch: 'main', head_sha: SHA, source: 'metadata', pr_title: 'Add X', pr_body: 'Body' }
const CP_CARDS: Card[] = [
  card({ id: 't_pimpl', workstream: PUBT, phase: 'implement', status: 'done', title: '[implement] Control-plane desktop UI', local_target: { ...LT, pr_title: 'feat(desktop): control-plane actions', pr_body: 'Verified locally.' }, created_at: 100 }),
  card({ id: 't_pvd', workstream: PUBT, phase: 'verify-diff', status: 'done', verdict: 'pass', local_target: { ...LT }, panel_id: 'vp_9a1', panel_vendor: 'openai', created_at: 110 }),
  card({ id: 't_pvb', workstream: PUBT, phase: 'verify-blackbox', status: 'done', verdict: 'pass', local_target: { ...LT }, panel_id: 'vp_9a1', panel_vendor: 'google', created_at: 111 }),
  card({ id: 't_dsd', workstream: DEST, phase: 'define', status: 'done', title: '[define] Spec', created_at: 150 }),
  card({ id: 't_dsg', workstream: DEST, phase: 'design', status: 'done', title: '[design] Decision History redesign', created_at: 200 }),
  card({ id: 't_ac1', workstream: DEST, phase: 'design', status: 'done', title: '[design] Candidate', created_at: 160, arena_id: 'ar_7f2c9a10', arena_role: 'candidate', arena_slot: 'c1-anthropic', arena_vendor: 'anthropic', arena_target: 'design' }),
]
const ARENAS = [{
  arena_id: 'ar_7f2c9a10', workstream: DEST, repo: 'omnim-ai/factonio', target: 'design', title: 'Decision History', status: 'judging', created_at: 100,
  candidates: [{ slot: 'c1-anthropic', vendor: 'anthropic', model: 'm', task_id: 't_ac1', status: 'done', artifact_ready: true }],
  judge: { task_id: 't_j', status: 'running', vendor: 'google', model: 'g', cross_vendor: true }, ready_for_synthesis: false, synthesized: false, canonical_artifact_exists: false, advisories: [],
}]
const CONSENSUS = {
  id: 'd_vpc_vp_9a1_pass', ts: '2026-11-25T17:00:00.000000Z', workstream: PUBT, repo_slug: 'omnim-ai-factonio', supersedes_id: null, superseded_by: [], is_superseded: false,
  phase: 'verify', actor: 'orchestrator', decision: 'verify_panel_consensus', why: 'panel', result: 'pass', evidence: { panel_id: 'vp_9a1', has_disagreement: false, disagreement_summary: null },
}

function mountControlPlane(os: FakeOs = makeOs()): Mounted {
  env.queryData = { cards: ok({ cards: CP_CARDS, counts: {}, arenas: ARENAS }), trail: ok({ decisions: [CONSENSUS], summary: {} }) }
  return mountPane({ focused: 'sess_demo', ctx: { os } })
}

const hasClass = (name: string) => (n: HostNode): boolean => String(n.props['className'] ?? '').split(/\s+/).includes(name)
// Body reading order: cards, strips, detail strips, history disclosures and the trail strip.
const BODY_ITEMS = ['fc-sb-panel', 'fc-sb-panel-foot', 'fc-sb-hist', 'fc-sb-trail', 'fc-sb-frame', 'fc-sb-unit', 'fc-sb-detail']
function bodyItem(n: HostNode): string {
  if (n.type === 'article') return `card:${String(prop(n, 'data-id'))}`
  const c = String(n.props['className'] ?? '').split(' ')
  return c.includes('fc-sb-arena') ? 'fc-sb-arena' : c[0] ?? ''
}
const bodyItemsOf = (node: HostNode): string[] =>
  findAll(node, n => n.type === 'article' || BODY_ITEMS.includes(String(n.props['className'] ?? '').split(' ')[0] ?? '')).map(h => bodyItem(h.node))
const wsBody = (tree: unknown, workstream: string): HostNode => get(section(tree, workstream), byCls('fc-sb-ws-body'))
// Nothing auto-opens: the owner clicks the publish-ready local unit's Publish change (gate) stage open.
const openPub = (m: Mounted, tree: unknown) => selectStage(m, tree, String(unitsOf(section(tree, PUBT))[0]?.key), 'gate')

describe('control-plane strips in the pane', () => {
  test('a completed human-turn workstream spotlights only the actionable card', () => {
    const m = mountControlPlane()
    let tree = openPub(m, m.render())
    const sec = section(tree, PUBT)
    expect([prop(sec, 'data-state'), prop(sec, 'data-human'), prop(get(sec, byAttr('data-action', 'toggle-ws')), 'aria-expanded')]).toEqual(['completed', 'true', 'true'])
    // Ready to publish: the warm amber human-action tone on both the badge and the branch icon.
    const badge = get(sec, hasClass('fc-sb-badge'))
    expect([prop(badge, 'data-tone'), normText(badge)]).toEqual(['warn', 'Ready to publish'])
    expect(unitsOf(sec)[0]?.git).toEqual(['branch', 'warn'])
    expect(prop(art(tree, 't_pimpl'), 'data-human')).toBe('true')
    // The Publish change stage opens its detail strip with only the actionable card; the trail strip closes the body.
    expect(bodyItemsOf(wsBody(tree, PUBT))).toEqual(['fc-sb-unit', 'fc-sb-detail', 'card:t_pimpl', 'fc-sb-trail'])
    const detail = get(sec, byCls('fc-sb-detail'))
    expect([prop(detail, 'data-stage'), normText(get(detail, byCls('fc-sb-detail-h')))]).toEqual(['gate', 'Publish change · Ready'])
    // The clean-pass panel strip folds inside the Code stage's detail strip.
    const unitKey = String(unitsOf(sec)[0]?.key)
    tree = selectStage(m, tree, unitKey, 'code')
    const codeOrder = bodyItemsOf(wsBody(tree, PUBT))
    expect(codeOrder.slice(0, 2)).toEqual(['fc-sb-unit', 'fc-sb-detail'])
    expect(codeOrder).toContain('fc-sb-panel')
    const strip = get(section(tree, PUBT), hasClass('fc-sb-panel'))
    expect([prop(strip, 'data-compact'), prop(strip, 'data-open')]).toEqual(['true', 'false'])
    expect(normText(get(strip, hasClass('fc-sb-strip-bar')))).not.toContain('vp_')
    // A first-pass unit has no round history.
    tree = selectStage(m, tree, unitKey, 'history')
    expect(find(section(tree, PUBT), byAttr('data-action', 'toggle-history'))).toBeNull()
  })

  // `repos/publish_merge.py` publish_change row for the exact verified target (`/trail` row or `governing_trail`).
  const published = (o: Record<string, unknown> = {}, ev: Record<string, unknown> = {}) => ({
    id: 'd_pub_77', ts: '2026-11-25T17:10:00.000000Z', workstream: PUBT, repo_slug: 'omnim-ai-factonio', supersedes_id: null, superseded_by: [], is_superseded: false, phase: 'publish', actor: 'human',
    decision: 'publish_change', why: 'Published.', result: 'published', evidence: { repo: 'omnim-ai/factonio', branch: 'feat/x', base_branch: 'main', head_sha: SHA, change_id: 77, url: 'https://github.com/omnim-ai/factonio/pull/77', draft: false, ...ev }, ...o,
  })
  // A historical `publish_pr` row names the Change only by `pr_number`.
  const historicalPr = (n: unknown) => {
    const row = published({ decision: 'publish_pr' })
    const { change_id: _drop, ...ev } = row.evidence
    return { ...row, evidence: { ...ev, pr_number: n } }
  }
  const mountPublished = (trail: unknown[], wsMeta: Record<string, unknown> = {}) => {
    env.queryData = { cards: ok({ cards: CP_CARDS, counts: {}, arenas: ARENAS, workstreams: { [PUBT]: wsMeta } }), trail: ok({ decisions: [CONSENSUS, ...trail], summary: {} }) }
    const m = mountPane({ focused: 'sess_demo' })
    return expandDisclosures(m, openPub(m, m.render()), { cards: true })
  }
  const publishCtas = (tree: unknown) => findAll(section(tree, PUBT), byAttr('data-action', 'publish-change')).length
  const pubBadge = (tree: unknown) => normText(get(section(tree, PUBT), hasClass('fc-sb-badge')))

  test('an already-published exact target offers no Publish CTA or Ready to publish state, even from an older backend', () => {
    expect([publishCtas(mountPublished([])), pubBadge(mountPublished([]))]).toEqual([1, 'Ready to publish'])
    for (const tree of [mountPublished([published()]), mountPublished([], { governing_trail: [published()] }), mountPublished([historicalPr(77)])]) {
      expect(publishCtas(tree)).toBe(0)
      expect(pubBadge(tree)).not.toBe('Ready to publish')
    }
    for (const stale of [published({ is_superseded: true }), published({ result: 'failed' }), published({}, { head_sha: 'b'.repeat(40) }), published({}, { change_id: 0 }), published({}, { change_id: '77' }), historicalPr(0), published({ decision: 'publish_pr' }, { change_id: null, pr_number: 77 })]) {
      expect(publishCtas(mountPublished([stale]))).toBe(1)
    }
  })

  // Summary mode against an older backend: `governing_trail` lacks the publish row, which only the workstream
  // `/trail?workstream=` query (loaded for an open Decisions strip) returns.
  const mountSummaryPublished = (governing: unknown, trailRows: unknown[]) => {
    const summary = { workstream: PUBT, repo: 'omnim-ai/factonio', mode: 'feature', state: 'active', human_turn: true, card_count: 3, running_count: 0, units: [] }
    const detail = { cards: CP_CARDS.filter(c => c['workstream'] === PUBT), counts: {}, arenas: [], workstreams: { [PUBT]: { mode: 'feature', merged_prs: [], governing_trail: governing } } }
    env.queryData = {
      workstreams: ok({ workstreams: [summary], counts: { unresolved_attention: 1, total_cards: 3 } }),
      'workstream-cards': ok(detail),
      // Like react-query: a never-enabled query has no rows.
      'workstream-trail': (o: UseQueryOptions<unknown>) => (o.enabled ? ok({ decisions: [CONSENSUS, ...trailRows] }) : { data: undefined, isLoading: true, isError: false }),
    }
    const m = mountPane({ storage: makeStorage({}), focused: 'sess_demo' })
    return { m, tree: openPub(m, expandDisclosures(m, m.render())) }
  }
  const wsTrailPolls = () => env.queries.filter(q => q.key[1] === 'workstream-trail' && q.key[2] === PUBT).map(q => [q.enabled, q.interval])
  const openTrailStrip = (m: Mounted, tree: unknown) => {
    fire(find(section(tree, PUBT), byAttr('data-action', 'toggle-trail')))
    return m.render()
  }

  test('summary mode: a published row loaded by the Decisions strip clears Publish on an older backend, without extra polling', () => {
    const { m, tree } = mountSummaryPublished([CONSENSUS], [published()])
    // Closed strip: no workstream /trail poll, so the governing_trail alone still asks to publish.
    expect([publishCtas(tree), pubBadge(tree), wsTrailPolls().every(([on, every]) => on === false && every === false)]).toEqual([1, 'Ready to publish', true])
    const opened = openTrailStrip(m, tree)
    expect([publishCtas(opened), pubBadge(opened) === 'Ready to publish']).toEqual([0, false])
    for (const stale of [published({ is_superseded: true }), published({ result: 'refused' }), published({}, { head_sha: 'b'.repeat(40) }), published({}, { head_sha: [SHA] }), published({}, { change_id: '77' })]) {
      const r = mountSummaryPublished([CONSENSUS], [stale])
      const after = openTrailStrip(r.m, r.tree)
      expect([stale, publishCtas(after), pubBadge(after)]).toEqual([stale, 1, 'Ready to publish'])
    }
  })

  test('summary mode: an unknown (null) governing_trail stays unknown even after the strip loads a published row', () => {
    const { m, tree } = mountSummaryPublished(null, [published()])
    const before = [publishCtas(tree), pubBadge(tree)]
    const opened = openTrailStrip(m, tree)
    expect([publishCtas(opened), pubBadge(opened)]).toEqual(before)
    expect(wsTrailPolls().some(([on]) => on === true)).toBe(true)
  })

  test('a promoted /cards payload renders the PR unit with the 3-section [CI | Reviews | Branch] Merge Gate card', () => {
    const PR77 = { repo: 'omnim-ai/factonio', number: 77, change_id: 77, url: 'https://github.com/omnim-ai/factonio/pull/77', head_sha: SHA, published: true }
    const promoted = CP_CARDS.map(c => (c['workstream'] === PUBT ? { ...c, pr: PR77, change: { forge: 'github', change_id: 77, url: PR77.url } } : c))
    const gate = {
      repo: 'omnim-ai/factonio', repo_slug: 'omnim-ai-factonio', forge: 'github', change_id: 77, change_ref: '#77', url: PR77.url, state: 'open', head_sha: SHA, ok: true, has_required_checks: true,
      reviews: { approved: true, unresolved_threads: 0 }, branch: { mergeable: true, behind: false }, ready_to_merge: true, checked_at: '2026-11-25T17:20:00Z', last_ok_at: '2026-11-25T17:20:00Z',
      ci: { checks: [{ name: 'lint', status: 'pass', optional: false, duration_s: 5 }] },
    }
    env.queryData = { cards: ok({ cards: promoted, counts: {}, arenas: ARENAS, workstreams: { [PUBT]: { change_gates: [gate], merged_prs: [] } } }), trail: ok({ decisions: [CONSENSUS, published()], summary: {} }) }
    const m = mountPane({ focused: 'sess_demo' })
    const tree = expandDisclosures(m, m.render(), { cards: true })
    expect(unitsOf(section(tree, PUBT)).map(u => u.key)).toEqual(['pr:omnim-ai/factonio#77'])
    expect(publishCtas(tree)).toBe(0)
    const card = get(section(tree, PUBT), hasClass('fc-vf-gate'))
    expect(get(card, byCls('fc-vf-ck-grid')).props['data-cols']).toBe('3')
    expect(findAll(card, byCls('fc-vf-ck')).map(h => h.node.props['data-check'])).toEqual(['ci', 'reviews', 'branch'])
  })

  test('the arena ledger header always reads Re-check; the verification panel strip keeps Re-evaluate', () => {
    const m = mountControlPlane()
    let tree = expandDisclosures(m, m.render(), { cards: true })
    const arenaLedger = () => get(section(tree, DEST), hasClass('fc-sb-arena-ledger'))
    const panelStrip = () => get(section(tree, PUBT), n => hasClass('fc-sb-panel')(n) && !hasClass('fc-sb-arena')(n))
    const openStrip = (strip: () => HostNode) => {
      if (prop(strip(), 'data-open') === 'true') return
      fire(find(strip(), byAttr('data-action', 'toggle-strip')))
      tree = m.render()
    }
    const reeval = (strip: HostNode) => get(strip, byAttr('data-action', 're-evaluate'))
    const re = reeval(get(arenaLedger(), hasClass('fc-sb-ledger-head')))
    expect({ label: prop(re, 'aria-label'), text: normText(re) }).toEqual({ label: 'Re-check arena', text: 'Re-check' })
    tree = revealCard(m, tree, 't_pvd')
    expect(prop(panelStrip(), 'data-compact')).toBe('true')
    openStrip(panelStrip)
    const btn = reeval(panelStrip())
    expect({ label: prop(btn, 'aria-label'), text: normText(btn), title: prop(btn, 'title') })
      .toEqual({ label: 'Re-evaluate verification panel', text: 'Re-evaluate Re-check', title: 'Re-evaluate verification panel' })
  })

  test('the Publish modal copies the full verified SHA and its CTA follows the draft checkbox', async () => {
    const os = makeOs()
    const m = mountControlPlane(os)
    let tree = expandDisclosures(m, openPub(m, m.render()), { cards: true })
    fire(find(art(tree, 't_pimpl'), byAttr('data-action', 'publish-change')))
    tree = m.render()
    const modal = () => get(tree, hasClass('fc-m'), 'publish modal')
    const copy = () => get(modal(), byAttr('data-action', 'copy-sha'))
    expect({ text: normText(copy()), label: prop(copy(), 'aria-label'), cls: prop(copy(), 'className'), tone: prop(copy(), 'data-tone') ?? null })
      .toEqual({ text: 'Copy', label: `Copy verified head SHA ${SHA}`, cls: 'fc-sha-copy', tone: null })
    await Promise.all(fire(find(modal(), byAttr('data-action', 'copy-sha'))).results)
    tree = m.render()
    expect([normText(copy()), prop(copy(), 'data-tone')]).toEqual(['Copied', 'ok'])
    expect(os.clipboard).toEqual([SHA])
    const draft = (checked: boolean) => {
      const box = get(modal(), n => n.props['data-field'] === 'draft' && n.type === 'input')
      ;(box.props['onChange'] as (e: unknown) => void)({ target: { checked } })
      tree = m.render()
      const go = get(modal(), n => n.type === 'button' && hasClass('fc-btn--primary')(n))
      return { text: normText(go), disabled: go.props['disabled'] === true, action: prop(go, 'data-action') }
    }
    expect(draft(true)).toEqual({ text: 'Publish draft change', disabled: false, action: 'publish-go' })
    expect(draft(false).text).toBe('Publish change')
  })
})

// --- /factonio Overview polish (the dashboard page beside the pane) ---------------------------------

const MODELS_OK = {
  models: {
    define: { provider: 'anthropic', model: 'claude-x', source: 'auxiliary.factonio_define' },
    design: { provider: 'anthropic', model: 'claude-design-m', source: 'auxiliary.factonio_design' },
    implement: { provider: 'openai', model: 'gpt-y', source: 'auxiliary.factonio_implement' },
    verify: { provider: '', model: 'solo-model', source: 'auxiliary.factonio_verify' },
    watchdog: {},
  },
  cross_model_warning: 'Verification uses the same model as Implementation!',
  verify_panel: {
    entries: [{ label: 'openai/gpt-5.4', vendor: 'openai', index: 0 }, { label: 'google/gemini-3-pro', vendor: 'google', index: 1 }],
    vendors: ['openai', 'google'], distinct_vendor_count: 2, duplicate_vendors: [], unknown_vendor_models: [], valid: true, warning: null, source: 'settings.verify_panel', advisories: [],
  },
  default_rigor: 'standard',
}

describe('Overview model routing chip and Phase Durations header', () => {
  test('Model routing is divided from Rigor in every state; Phase Durations carries its compact header', () => {
    const states: Record<string, QueryResult> = {
      ready: ok(MODELS_OK),
      loading: { data: undefined, isLoading: true, isError: false },
      error: { data: undefined, isLoading: false, isError: true },
    }
    for (const [state, models] of Object.entries(states)) {
      env.queryData = { models }
      const tree = mountPage('overview').render()
      const route = get(tree, hasClass('fc-route'), 'model routing chip')
      expect([state, prop(route, 'data-state'), childNodes(route).slice(0, 2).map(c => prop(c, 'className'))])
        .toEqual([state, state, ['fc-route-k fc-route-title', 'fc-route-sep']])
      expect(normText(get(tree, hasClass('fc-dur-head')))).toBe('Phase Durations median & P90 per card')
    }
  })
})

describe('forge-neutral Change chips', () => {
  const MR = 'https://gitlab.internal:8443/grp/sub/app/-/merge_requests/5'
  const loose = (id: string, o: Card) => card({ id, workstream: null, phase: 'other', status: 'triage', title: `Loose ${id}`, created_at: 600, ...o })
  const CHANGES: Card[] = [
    loose('t_gl', { pr: { repo: 'grp/sub/app', number: 5, url: MR }, change: { forge: 'gitlab', change_id: 5, url: MR } }),
    loose('t_lo', { pr: { repo: 'local/tool', number: 3, url: null }, change: { forge: 'local', change_id: 3, url: null } }),
    loose('t_nf', { pr: { repo: 'acme/app', number: 4, url: 'https://github.com/acme/app/pull/4' }, change: { forge: 'local', change_id: 4, url: null } }),
  ]
  test('a GitLab MR links from its change url; a null url renders a plain label, never a github.com link', () => {
    const m = mountCards(cardsOk(CHANGES))
    let tree = m.render()
    for (const id of ['t_gl', 't_lo', 't_nf']) tree = revealCard(m, tree, id)
    const chip = (id: string) => {
      const h = must(find(art(tree, id), byCls('fc-sb-pr')), `${id} chip`).node
      return [h.type, prop(h, 'href') ?? null, prop(h, 'data-link') ?? null, normText(h)]
    }
    expect(chip('t_gl')).toEqual(['a', MR, null, 'app#5'])
    expect(chip('t_lo')).toEqual(['span', null, 'none', 'tool#3'])
    expect(chip('t_nf')).toEqual(['span', null, 'none', 'app#4'])
    expect(findAll(tree, n => typeof n.props['href'] === 'string').map(h => prop(h.node, 'href'))).toEqual([MR])
  })

  test('a loose non-framing shared card keeps its title and Change link through every disclosure, never a ledger row', () => {
    const m = mountCards(cardsOk([CHANGES[0]!]))
    let tree = m.render()
    for (const action of ['toggle-ws', 'toggle-card']) {
      for (const hit of findAll(tree, byAttr('data-action', action))) if (prop(hit.node, 'aria-expanded') !== 'true') fire(hit)
      tree = m.render()
    }
    expect(findAll(tree, byAttr('data-action', 'open-change')).map(h => prop(h.node, 'href'))).toEqual([MR])
    expect([normText(tree).includes('Loose t_gl'), findAll(tree, hasClass('fc-sb-lg-item')).length, findAll(tree, hasClass('fc-sb-card')).length]).toEqual([true, 0, 1])
  })
})
