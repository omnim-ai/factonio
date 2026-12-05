// Workstream modes and Arena on the Desktop UI: workstream modes (perf / refactor / investigate + read-only report),
// the `/arena` strip, arena card tags and drawer rows, Decision Trail evidence pills, the
// Repositories harness badge, older backends without `workstreams` / `arenas`, a sidebar that
// never renders private-barrier text, and the 12-phase Decision Trail bar with its result tones.
import { describe, expect, test } from 'bun:test'
import type { HostNode, Mounted, RecordedQuery } from './harness'
import { byAttr, byCls, env, expandDisclosures, find, findAll, fire, hasCls, mountPage, mountPane, must, normText, openDrawer, text } from './harness'
import { computeWorkstreamArenas, workstreamMode } from '../pure/panels'
import { summarizeHarnessBadge } from '../pure/repos'
import { type ForgeLinks, forgeLinks } from '../pure/forge'
import { evidencePills } from '../pure/trail'

type Rec = Record<string, unknown>
const J = (v: unknown): unknown => JSON.parse(JSON.stringify(v))
const BARRIER = /holdout/i

// --- tree readers ---------------------------------------------------------------------------------

const isHostNode = (v: unknown): v is HostNode => typeof v === 'object' && v !== null && !Array.isArray(v) && 'props' in v
const classOf = (n: unknown): string => (isHostNode(n) ? String(n.props['className'] ?? '') : '')
const kidsOf = (n: HostNode): unknown[] => {
  const c = n.props['children']
  return (Array.isArray(c) ? c : [c]).filter(Boolean)
}
const childClasses = (n: HostNode): string[] => kidsOf(n).map(classOf)
const within = (n: HostNode, pred: (x: HostNode) => boolean, what: string): HostNode => must(find(n, pred), what).node
const opt = (v: unknown): unknown => v ?? null

const ICON_SIG: readonly (readonly [string, string])[] = [
  ['attention', 'M6 1.6 10.8 10H1.2z'], ['check', 'M2.5 6.3 5 8.7l4.5-5.2'], ['x', 'M3.5 3.5l5 5M8.5 3.5l-5 5'],
  ['queued', 'M6 3.6V6l1.6 1.1'], ['trend', 'M1.8 8.6l2.7-2.7 1.9 1.9 3.8-3.8'], ['retry', 'M9.6 5.2A3.8 3.8 0 1 0 9 8'],
  ['eye', 'M1.2 6S3 2.8 6 2.8 10.8 6 10.8 6 9 9.2 6 9.2 1.2 6 1.2 6z'], ['arena', 'M1.8 2.6 5 6 1.8 9.4'],
  ['shieldOk', 'M4.4 6.1 5.5 7.2 7.6 4.9'], ['shield', 'M6 1.5 9.8 3v3c0 2.2-1.6 3.8-3.8 4.5C3.8 9.8 2.2 8.2 2.2 6V3z'],
  ['doc', 'M3 1.6h4l2 2v6.8H3z'],
]

function circleIcon(kids: readonly HostNode[]): string {
  const circle = kids.find(k => k.type === 'circle')
  if (circle?.props['strokeDasharray'] === '15 11') return 'spin'
  if (circle !== undefined && kids.length === 1 && circle.props['r'] === 4.2) return 'pending'
  return 'other'
}

/** The named glyph inside `node` (matched by its path signature), or null without an svg. */
function iconOf(node: HostNode): string | null {
  const svg = node.type === 'svg' ? node : find(node, n => n.type === 'svg')?.node
  if (svg === undefined) return null
  const kids = kidsOf(svg).filter(isHostNode)
  const ds = kids.map(k => k.props['d'])
  for (const [name, d] of ICON_SIG) if (ds.includes(d)) return name
  return circleIcon(kids)
}

function propStrings(props: Rec, out: string[]): void {
  for (const [k, v] of Object.entries(props)) {
    if (k === 'children') continue
    if (typeof v === 'string') out.push(v)
    else if (typeof v === 'object' && v !== null && !Array.isArray(v) && k !== 'style') out.push(JSON.stringify(v))
  }
}

/** Every string reachable in a rendered tree: text and every string prop (titles, aria labels, hrefs). */
function allStrings(node: unknown, out: string[] = []): string[] {
  if (typeof node === 'string' || typeof node === 'number') out.push(String(node))
  else if (Array.isArray(node)) for (const n of node) allStrings(n, out)
  else if (isHostNode(node)) {
    propStrings(node.props, out)
    allStrings(node.props['children'], out)
  }
  return out
}
const barrierStrings = (tree: unknown): string[] => allStrings(tree).filter(s => BARRIER.test(s))

// Body reading order: cards, strips, detail strips, history disclosures and the trail strip (DOM order).
const BODY_ITEMS = ['fc-sb-panel', 'fc-sb-panel-foot', 'fc-sb-hist', 'fc-sb-trail', 'fc-sb-frame', 'fc-sb-unit', 'fc-sb-detail']
function bodyItemOf(n: HostNode): string {
  const c = classOf(n).split(' ')
  if (n.type === 'article') return `card:${String(n.props['data-id'])}`
  return c.includes('fc-sb-arena') ? 'fc-sb-arena' : c[0] ?? ''
}
const bodyItemsOf = (node: HostNode): string[] =>
  findAll(node, n => n.type === 'article' || BODY_ITEMS.includes(classOf(n).split(' ')[0] ?? '')).map(h => bodyItemOf(h.node))

interface StripInit { compact: unknown; open: unknown; bar: string; body: boolean }
type Strips = Record<string, StripInit>

const readTag = (t: HostNode) => ({ text: normText(t), tone: opt(t.props['data-tone']), title: t.props['title'] })

function readCallout(s: HostNode) {
  const co = find(s, hasCls('fc-sb-callout'))?.node
  if (co === undefined) return null
  return { kind: co.props['data-kind'], tone: opt(co.props['data-tone']), role: co.props['role'], text: normText(co), title: within(co, hasCls('fc-sb-callout-body'), 'callout body').props['title'] }
}

/** One Inline Ledger row (stage, candidate or judge) as rendered on its 1-line button. */
function readRow(item: HostNode) {
  const row = within(item, hasCls('fc-sb-lg-row'), 'ledger row')
  const dur = within(row, hasCls('fc-sb-dur'), 'row duration')
  return {
    id: opt(item.props['data-id']), role: item.props['data-role'], tone: row.props['data-tone'], title: row.props['title'],
    name: normText(within(row, hasCls('fc-sb-lg-name'), 'row name')), model: normText(within(row, hasCls('fc-sb-lg-model'), 'row model')),
    dur: normText(dur), note: opt(dur.props['data-note']), same: find(row, hasCls('fc-sb-lg-same')) !== null,
  }
}
const rowsOf = (n: HostNode) => findAll(n, hasCls('fc-sb-lg-item')).map(h => readRow(h.node))

// The unified Arena ledger card of a section (callouts render above it in the framing body).
function readArena(sec: HostNode) {
  const s = find(sec, hasCls('fc-sb-arena-ledger'))?.node
  if (s === undefined) return null
  const head = within(s, hasCls('fc-sb-ledger-head'), 'ledger head')
  const re = find(head, byAttr('data-action', 're-evaluate'))?.node
  const title = within(head, hasCls('fc-sb-ledger-title'), 'ledger title')
  const rowText = findAll(s, hasCls('fc-sb-lg-row')).map(h => text(h.node)).join(' ')
  return {
    label: s.props['aria-label'],
    role: s.props['role'],
    status: s.props['data-status'],
    title: normText(title),
    topic: title.props['title'],
    headOrder: childClasses(head),
    tag: readTag(within(head, hasCls('fc-sb-lpill'), 'status pill')),
    recheck: re === undefined ? null : normText(re),
    rawIds: `${text(head)} ${rowText}`.match(/\b(?:vp|ar|t)_[a-z0-9_]+\b/gi) ?? [],
    rows: rowsOf(s),
    callout: readCallout(within(sec, n => classOf(n) === 'fc-sb-frame', 'framing')),
  }
}

function readMode(sec: HostNode) {
  const mode = find(sec, hasCls('fc-sb-mode'))?.node
  return mode === undefined ? null : { kind: mode.props['data-mode'], text: normText(mode), title: mode.props['title'], icon: iconOf(mode) }
}

// Investigations carry their report state on the shared framing strip (`Report ready` / `Report pending`).
function readReport(sec: HostNode) {
  const rep = find(sec, n => n.props['className'] === 'fc-sb-step' && n.props['data-step'] === 'report')?.node
  if (rep === undefined) return null
  const frame = find(sec, n => n.props['className'] === 'fc-sb-frame')?.node
  const btn = frame === undefined ? undefined : find(frame, byAttr('data-action', 'open-report'))?.node
  return { tone: rep.props['data-tone'], text: normText(rep), button: btn === undefined ? null : { text: normText(btn), title: btn.props['title'] } }
}

const lastClass = (n: unknown): string => classOf(n).split(' ').at(-1) ?? ''
function readCard(a: HostNode) {
  const tag = find(a, hasCls('fc-sb-arena-tag'))?.node
  return {
    arenaTag: tag === undefined ? null : { text: normText(tag), title: tag.props['title'], role: tag.props['data-arena-role'] },
    panelChip: find(a, n => n.props['data-panel-vendor'] !== undefined && n.props['data-panel-vendor'] !== null) !== null,
    topOrder: kidsOf(within(a, hasCls('fc-sb-card-top'), 'card top')).map(lastClass),
  }
}

function readBody(sec: HostNode) {
  const body = find(sec, n => typeof n.props['id'] === 'string' && n.props['id'].startsWith('fc-sb-ws-'))?.node
  if (body === undefined) return { bodyOrder: null, cardsOrder: null }
  const bodyOrder = kidsOf(body).map(n => classOf(n).split(' ').filter(c => c !== 'fc-sb-panel').join(' ') || classOf(n))
  return { bodyOrder, cardsOrder: bodyItemsOf(body) }
}

function readSection(sec: HostNode, _strips: Strips) {
  const head = childClasses(within(sec, byCls('fc-sb-ws-r1'), 'workstream header row 1'))
  return {
    label: sec.props['aria-label'],
    dataMode: opt(sec.props['data-mode']),
    labelRow: head.filter(c => c === 'fc-sb-ws-label' || c.startsWith('fc-sb-mode')),
    headRow: head,
    mode: readMode(sec),
    report: readReport(sec),
    ...readBody(sec),
    arena: readArena(sec),
    ledger: rowsOf(sec),
    cards: Object.fromEntries(findAll(sec, n => n.type === 'article' && classOf(n) === 'fc-sb-card').map(a => [String(a.node.props['data-id']), readCard(a.node)])),
  }
}
type Section = ReturnType<typeof readSection>

const sectionsOf = (tree: unknown, strips: Strips): Record<string, Section> =>
  Object.fromEntries(findAll(tree, n => n.type === 'section').map(h => [String(h.node.props['data-workstream']), readSection(h.node, strips)]))

const ddField = (dd: HostNode): string => String(dd.props['data-field'])
const vendorRow = (t: HostNode) => ({ text: normText(t), run: opt(t.props['data-run']), cross: opt(t.props['data-cross']), icon: iconOf(t) })

function modePill(dl: HostNode) {
  const p = find(dl, hasCls('fc-sb-mode'))?.node
  return p === undefined ? null : { kind: p.props['data-mode'], ro: find(p, hasCls('fc-sb-mode-ro')) !== null }
}

function reportTitle(dds: readonly HostNode[]): unknown {
  const d = dds.find(dd => ddField(dd) === 'report')
  const mono = d === undefined ? undefined : find(d, hasCls('fc-sb-mono'))?.node
  return mono === undefined ? null : mono.props['title']
}

function readDrawer(tree: unknown, id: string) {
  const art = must(find(tree, n => n.type === 'article' && n.props['data-id'] === id), `card ${id}`).node
  const dl = within(art, n => n.type === 'dl', `drawer of ${id}`)
  const dds = findAll(dl, n => n.type === 'dd').map(h => h.node)
  const perField = <T,>(fn: (dd: HostNode) => T): Record<string, T> => Object.fromEntries(dds.map(dd => [ddField(dd), fn(dd)]))
  return {
    order: dds.map(ddField),
    labels: findAll(dl, n => n.type === 'dt').map(h => normText(h.node)),
    fields: perField(normText),
    tags: perField(dd => findAll(dd, hasCls('fc-sb-tag')).map(t => ({ text: normText(t.node), tone: opt(t.node.props['data-tone']) }))),
    chips: perField(dd => findAll(dd, hasCls('fc-sb-vendor')).map(t => vendorRow(t.node))),
    modePill: modePill(dl),
    reportTitle: reportTitle(dds),
  }
}

// --- sidebar mounting -----------------------------------------------------------------------------

interface Pane { tree: unknown; m: Mounted; strips: Strips; queries: RecordedQuery[] }
const stripKey = (n: HostNode): string => String(n.props['data-arena'] ?? n.props['data-panel'])
const isStrip = hasCls('fc-sb-strip')

/** Strip state as first rendered (before folded strips are opened), keyed by arena / panel id. */
function recordStrips(tree: unknown): Strips {
  const out: Strips = {}
  for (const h of findAll(tree, isStrip)) {
    out[stripKey(h.node)] = {
      compact: h.node.props['data-compact'],
      open: h.node.props['data-open'],
      bar: normText(within(h.node, hasCls('fc-sb-strip-bar'), 'strip bar')),
      body: find(h.node, hasCls('fc-sb-strip-body')) !== null,
    }
  }
  return out
}

function openFoldedStrips(m: Mounted, tree: unknown, strips: Strips): unknown {
  for (const key of Object.keys(strips)) {
    const h = find(tree, n => isStrip(n) && stripKey(n) === key && n.props['data-open'] === 'false')
    if (h === null) continue
    fire(find(h.node, byAttr('data-action', 'toggle-strip')))
    tree = m.render()
  }
  return tree
}

const ready = (data: unknown) => ({ data, isLoading: false, isError: false })

function renderPane(data: Rec, decisions: unknown[] = [], openIds: readonly string[] = []): Pane {
  env.queryData = { cards: ready(data), trail: ready({ decisions, summary: {} }) }
  const base = mountPane({ focused: 'sess_demo' })
  const queries: RecordedQuery[] = []
  const m: Mounted = { ...base, render: () => { const t = base.render(); queries.push(...env.queries); return t } }
  let tree = expandDisclosures(m, m.render(), { cards: true })
  const strips = recordStrips(tree)
  tree = openFoldedStrips(m, tree, strips)
  for (const id of openIds) tree = openDrawer(m, tree, id)
  return { tree, m, strips, queries }
}

const firstSection = (p: Pane): Section => readSection(must(find(p.tree, n => n.type === 'section'), 'section').node, p.strips)

// --- fixtures -------------------------------------------------------------------------------------

const TN = 'omnim-ai-factonio-wave-5-ui'
const PERF = 'omnim-ai-factonio-wave-5-desktop-ui'
const INV = 'omnim-ai-factonio-cache-miss-spike'
const REF = 'omnim-ai-factonio-split-orchestrator'
const BUG = 'omnim-ai-factonio-fix-login'
const GH = 'omnim-ai/factonio'
const GH_LINKS = forgeLinks({ forge: 'github', repo: GH, url: `https://github.com/${GH}` })
const PR = { repo: GH, number: 141, url: 'https://github.com/omnim-ai/factonio/pull/141' }
const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const wcard = (o: Rec): Rec => ({ ...base, status: 'done', created_at: 100, ...o })
const NO_MODE = { mode: null, readOnly: false, reportName: null, reportExists: false }

const cand = (slot: string, vendor: string, status: string, isReady: boolean): Rec =>
  ({ slot, vendor, model: `${vendor}/m`, task_id: `t_${slot}`, status, artifact_ready: isReady })
const arena = (o: Rec = {}): Rec => ({
  arena_id: 'ar_7f2c9a10', workstream: TN, repo: GH, target: 'design', title: 'Sidebar layout', status: 'judging', created_at: 100,
  candidates: [cand('c1-anthropic', 'anthropic', 'done', true), cand('c2-openai', 'openai', 'done', true)],
  judge: { task_id: 't_judge', status: 'running', vendor: 'google', model: 'google/gemini', cross_vendor: true },
  ready_for_synthesis: true, synthesized: false, canonical_artifact_exists: false, advisories: [], ...o,
})
const tagged = (id: string, role: string, extra: Rec): Rec =>
  ({ id, workstream: TN, status: 'done', created_at: 10, arena_id: 'ar_legacy01', arena_role: role, arena_target: 'define', ...extra })
const startRow = (workstream: string, m: string, readOnly: boolean, ts: string) =>
  ({ id: `d_sw_${m}`, ts, workstream, decision: 'start_workstream', phase: 'define', evidence: { mode: m, read_only: readOnly } })
const mode = (ws: unknown, cards: unknown = [], rows: unknown = [], workstream = TN) => workstreamMode(workstream, ws, cards as never, rows as never)
const api = (o: Rec) => ({ [TN]: o })

// --- pure workstream-mode helpers ----------------------------------------------------------------------

describe('workstreamMode', () => {
  test('resolves the API mode and renders report_path as a basename (POSIX or Windows) for investigations only', () => {
    expect(mode(api({ mode: 'perf', read_only: false, report_path: null, report_exists: false }))).toEqual({ mode: 'perf', readOnly: false, reportName: null, reportExists: false })
    expect(mode(api({ mode: 'investigate', read_only: true, report_path: '/home/u/.hermes/plugin-data/factonio/runs/x/investigation.md', report_exists: true })))
      .toEqual({ mode: 'investigate', readOnly: true, reportName: 'investigation.md', reportExists: true })
    expect(mode(api({ mode: 'investigate', read_only: true, report_path: 'C:\\runs\\x\\report.md', report_exists: false })).reportName).toBe('report.md')
    expect(mode(api({ mode: 'investigate', read_only: true, report_path: '/runs/x/holdout/investigation.md', report_exists: true })).reportName).toBeNull()
    const refactor = mode(api({ mode: 'refactor', read_only: false, report_path: '/runs/x/investigation.md', report_exists: true }))
    expect([refactor.reportName, refactor.reportExists]).toEqual([null, false])
  })

  test('falls back from a null API mode to the newest card workstream_mode, then the newest start_workstream row', () => {
    expect(mode(api({ mode: null, read_only: false, report_path: null, report_exists: false }), [{ id: 't1', workstream_mode: 'refactor', created_at: 5 }]).mode).toBe('refactor')
    expect(mode(undefined, [{ id: 't1', workstream_mode: 'bug', created_at: 1 }, { id: 't2', workstream_mode: 'perf', created_at: 9 }, { id: 't3', created_at: 20 }]).mode).toBe('perf')
    const trail = mode(undefined, [{ id: 't1', created_at: 1 }], [startRow(TN, 'refactor', false, '2026-11-01T10:00:00Z'), startRow(TN, 'investigate', false, '2026-11-02T10:00:00Z')])
    expect([trail.mode, trail.readOnly]).toEqual(['investigate', true])
  })

  test('other workstreams, unknown modes, missing inputs and an empty workstream resolve no mode', () => {
    expect(mode(undefined, [], [startRow('other-workstream', 'perf', false, '2026-11-01T10:00:00Z')])).toEqual(NO_MODE)
    expect(mode(api({ mode: 'chaos' }), [{ id: 't', workstream_mode: 'zzz' }])).toEqual(NO_MODE)
    expect(mode(undefined, undefined, undefined)).toEqual(NO_MODE)
    expect(mode({ '': { mode: 'perf' } }, [], [], '')).toEqual(NO_MODE)
  })
})

describe('computeWorkstreamArenas', () => {
  const arenas = (workstream: string, cards: unknown, apiArenas: unknown) => J(computeWorkstreamArenas(workstream, cards as never, apiArenas)) as Rec[]

  test('keeps workstream-scoped API arenas in API order; an explicit (even empty) API list wins over card tags', () => {
    const a = arenas(TN, [], [arena({ arena_id: 'ar_new', created_at: 200 }), arena({ arena_id: 'ar_other', workstream: 'someone-else' }), arena({ arena_id: 'ar_old', created_at: 100 })])
    expect(a.map(x => x['arena_id'])).toEqual(['ar_new', 'ar_old'])
    expect(must(a[0])['legacy']).toBe(false)
    expect(arenas(TN, [tagged('t_a', 'candidate', { arena_vendor: 'openai' })], [])).toEqual([])
    expect(arenas('', [], [arena({ workstream: '' })])).toEqual([])
  })

  test('sanitizes API arenas: barrier ids, titles, advisories, vendors and junk entries are dropped', () => {
    const san = arenas(TN, [], [arena({
      title: 'Read holdout/s1.md', advisories: ['see holdout/s2.md', 'Judge waiting on c2-openai'],
      candidates: [{ slot: 'c1', vendor: 'anthropic', model: { nested: true }, task_id: 7, status: 'done', artifact_ready: 'yes', holdout_files: 3 }],
      judge: { task_id: 't_j', status: 'running', vendor: 'HOLDOUT-vendor', model: null, cross_vendor: 'true' },
    }), arena({ arena_id: 'ar_holdout_x' }), { workstream: TN }, null, 'junk'])
    expect(san.map(x => x['arena_id'])).toEqual(['ar_7f2c9a10'])
    const s = must(san[0])
    expect(s['title']).toBeNull()
    expect(s['advisories']).toEqual(['Judge waiting on c2-openai'])
    expect(s['candidates']).toEqual([{ slot: 'c1', vendor: 'anthropic', model: null, task_id: null, status: 'done', artifact_ready: null }])
    // The "true" string is not a bool.
    expect((s['judge'] as Rec)['cross_vendor']).toBeNull()
    expect((s['judge'] as Rec)['vendor']).toBeNull()
    expect(JSON.stringify(san)).not.toMatch(BARRIER)
  })

  test('older backends rebuild one legacy arena from card tags', () => {
    const leg = arenas(TN, [
      tagged('t_c1', 'candidate', { arena_slot: 'c1-anthropic', arena_vendor: 'anthropic', status: 'done', created_at: 10 }),
      tagged('t_c2', 'candidate', { arena_slot: 'c2-openai', arena_vendor: 'openai', status: 'running', created_at: 11 }),
      tagged('t_j', 'judge', { arena_vendor: 'google', status: 'todo', created_at: 12 }),
      { id: 't_plain', workstream: TN, status: 'done', created_at: 13 },
    ], undefined)
    expect(leg.length).toBe(1)
    const l = must(leg[0])
    expect([l['arena_id'], l['target'], l['status'], l['legacy']]).toEqual(['ar_legacy01', 'define', null, true])
    expect((l['candidates'] as Rec[]).map(c => [c['slot'], c['vendor'], c['status']])).toEqual([['c1-anthropic', 'anthropic', 'done'], ['c2-openai', 'openai', 'running']])
    const judge = l['judge'] as Rec
    expect([judge['task_id'], judge['vendor'], judge['cross_vendor']]).toEqual(['t_j', 'google', null])
  })
})

interface PillRow { key: unknown; label: unknown; text: unknown; tone: unknown; href: unknown; title: unknown }
const pills = (decision: string, evidence: Rec, gh: ForgeLinks | null = GH_LINKS): PillRow[] =>
  (J(evidencePills({ decision, evidence } as never, gh)) as Rec[]).map(p => ({ key: p['key'], label: p['label'] || null, text: p['text'], tone: p['tone'] || null, href: p['href'] || null, title: p['title'] }))
const brief = (ps: readonly PillRow[]) => ps.map(x => [x.key, x.label, x.text, x.tone])
const byKey = (ps: readonly PillRow[]): Record<string, PillRow> => Object.fromEntries(ps.map(p => [String(p.key), p]))

describe('evidencePills for workstream-mode, arena, intake and eval decisions', () => {
  test('start_workstream shows the mode and a read-only pill only when read_only is true', () => {
    expect(brief(pills('start_workstream', { mode: 'investigate', read_only: true, skill: 'factonio:define', skip_define: false })).slice(0, 2))
      .toEqual([['mode', 'mode', 'investigate', 'info'], ['read_only', null, 'read-only', 'warn']])
    expect(brief(pills('start_workstream', { kind: 'perf', read_only: false }))).toEqual([['kind', 'mode', 'perf', 'info']])
  })

  test('arena decisions show the arena, target, candidate vendors (or a count) and the judge', () => {
    const spawn = pills('spawn_arena', { arena_id: 'ar_7f2c9a10', target: 'define', candidates: [{ slot: 'c1', vendor: 'anthropic' }, { slot: 'c2', vendor: 'openai' }], judge_task_id: 't_j' })
    expect(brief(spawn).slice(0, 3)).toEqual([['arena_id', 'arena', 'ar_7f2c9a10', null], ['target', 'target', 'define', null], ['candidates', 'candidates', 'anthropic · openai', null]])
    expect(brief(pills('arena_synthesis', { arena_id: 'ar_1', candidates: ['a', 'b', 'c', 'd'], judge_vendor: 'google' })))
      .toEqual([['arena_id', 'arena', 'ar_1', null], ['candidates', 'candidates', '4', null], ['judge_vendor', 'judge', 'google', null]])
  })

  test('issue intake triage and verify-fix pills link issues and PRs and tone the verdict', () => {
    const tri = brief(pills('issue_intake_triage', { repo: GH, issue_numbers: [412, 413, 414], counts: { stop_the_line: 1, actionable: 1, no_action: 1 }, stop_the_line: [412], actionable: [413], verify_existing_fix: [] }))
    expect(tri.slice(0, 3)).toEqual([['stop_the_line', null, 'stop the line 1', 'bad'], ['actionable', null, 'actionable 1', 'info'], ['issue_numbers', 'issues', '3', null]])
    expect(tri.map(x => x[0])).not.toContain('counts')
    const vf = byKey(pills('issue_intake_verify_fix', { pr_number: 44, head_sha: 'abcdef1234', issue_number: 412, verdict: 'verified_fix' }))
    expect(must(vf['issue_number']).href).toBe('https://github.com/omnim-ai/factonio/issues/412')
    expect(must(vf['issue_number']).text).toBe('#412')
    expect(must(vf['verdict']).tone).toBe('ok')
    expect(must(vf['pr_number']).href).toBe('https://github.com/omnim-ai/factonio/pull/44')
    const noGh = byKey(pills('issue_intake_verify_fix', { issue_number: 412, verdict: 'fix_incomplete' }, null))
    const issue = must(noGh['issue_number'])
    expect([issue.href, issue.label, issue.text]).toEqual([null, 'issue', '#412'])
    expect(must(noGh['verdict']).tone).toBe('bad')
  })

  test('skill_eval shows the winner (never a duplicate verdict), disqualified variants and ties', () => {
    const se = pills('skill_eval', { pair_id: 'p1', eval_phase: 'define', winner: 'B', winner_label: 'define-v3', verdict: 'B', decided_by: 'judge', disqualified: ['A'], scores: { A: 1 } })
    expect(brief(se).slice(0, 4)).toEqual([['winner_label', 'winner', 'define-v3', 'ok'], ['disqualified', 'disqualified', 'A', 'bad'], ['eval_phase', 'eval phase', 'define', null], ['decided_by', 'decided by', 'judge', null]])
    expect(se.map(x => x.key)).not.toContain('verdict')
    expect(brief(pills('skill_eval', { winner: 'none', disqualified: ['A', 'B'] }))).toEqual([['disqualified', 'disqualified', 'A, B', 'bad']])
    expect(brief(pills('skill_eval', { winner: 'tie' }))).toEqual([['winner', 'winner', 'tie', 'warn']])
  })

  test('keys outside their decision family still render through the generic loop', () => {
    expect(brief(pills('spawn_verify', { kind: 'diff', verdict: 'pass' }))).toEqual([['kind', 'kind', 'diff', null], ['verdict', 'verdict', 'pass', null]])
  })

  test('drop every private-barrier reference: keys, values, arrays, nested, fullwidth, ANSI-split, zero-width and control-char spellings', () => {
    const esc = String.fromCharCode(27)
    expect(pills('arena_synthesis', {
      holdout_files: 3, path: '/runs/x/holdout/a.md', note: 'HOLDOUT scenario 2', list: ['ok', 'holdout'], nested: { deep: ['x', { p: 'holdout' }] },
      wide: 'ｈｏｌｄｏｕｔ', ansi: `hold${esc}[31mout`, zw: 'hold\u200bout', ctrl: 'hold\u0007out', ['hold\u200dout_key']: 1,
    })).toEqual([])
    expect(pills('start_workstream', { holdout_dir: 'x' })).toEqual([])
    expect(pills('start_workstream', { mode: 'see holdout/' })).toEqual([])
  })
})

describe('summarizeHarnessBadge', () => {
  const full = { present: true, mode: 'full', required_hooks: 4, optional_hooks: 1, invariant_hooks: 2, visual_diff_hooks: 2, frozen_visual_hooks: 1, has_manifest_error: false }
  const absent = { present: false, mode: 'absent', required_hooks: 0, optional_hooks: 0, invariant_hooks: 0, visual_diff_hooks: 0, frozen_visual_hooks: 0, has_manifest_error: false }
  const hb = (h: unknown) => must(summarizeHarnessBadge(h), 'harness badge')

  test('full, single-hook, md-only, error and absent states with their tooltips', () => {
    const f = hb(full)
    expect([f.state, f.key, f.text]).toEqual(['ok', 'harness', '5 hooks · 1 frozen'])
    expect(f.title.split('\n')).toEqual(['Harness · full mode', '4 required + 1 optional hooks', '2 invariant · 2 visual_diff (1 frozen baseline)', 'Read from .factonio/harness.json'])
    expect(hb({ ...full, required_hooks: 1, optional_hooks: 0, frozen_visual_hooks: 0, visual_diff_hooks: 0 }).text).toBe('1 hook')
    const md = hb({ ...full, mode: 'verify_md_only', required_hooks: 0, optional_hooks: 0 })
    expect([md.state, md.text]).toEqual(['ok', 'md only'])
    // An error wins over present.
    const err = hb({ ...full, has_manifest_error: true })
    expect([err.state, err.text]).toEqual(['error', 'error'])
    expect(err.title).toContain('Run: hermes factonio harness check')
    const a = hb(absent)
    expect([a.state, a.key, a.text]).toEqual(['absent', null, 'no harness'])
    for (const b of [f, md, err, a]) expect(b.sr).toBeTruthy()
  })

  test('garbage counts read zero; legacy and nullish payloads render nothing', () => {
    const g = hb({ present: true, mode: '<b>', required_hooks: -1, optional_hooks: 'x', frozen_visual_hooks: 1.5 })
    expect(g.text).toBe('0 hooks')
    expect(g.title).toContain('Harness · unknown mode')
    expect(summarizeHarnessBadge(undefined)).toBeNull()
    expect(summarizeHarnessBadge(null)).toBeNull()
  })
})

// --- rendered sidebar -----------------------------------------------------------------------------

const W5_CARDS = [
  wcard({ id: 't_p_def', workstream: PERF, phase: 'define', title: '[define] Spec', created_at: 100, workstream_mode: 'perf' }),
  wcard({ id: 't_p_c1', workstream: PERF, phase: 'design', title: '[design] Candidate: sidebar layout', created_at: 110, workstream_mode: 'perf', model: 'claude-opus-4-1', arena_id: 'ar_7f2c9a10', arena_role: 'candidate', arena_slot: 'c1-anthropic', arena_vendor: 'anthropic', arena_target: 'design' }),
  wcard({ id: 't_p_c2', workstream: PERF, phase: 'design', title: '[design] Candidate: sidebar layout', created_at: 111, workstream_mode: 'perf', arena_id: 'ar_7f2c9a10', arena_role: 'candidate', arena_slot: 'c2-openai', arena_vendor: 'openai', arena_target: 'design', panel_vendor: 'openai' }),
  wcard({ id: 't_p_j', workstream: PERF, phase: 'design', status: 'running', title: '[design] Judge arena candidates', created_at: 120, workstream_mode: 'perf', arena_id: 'ar_7f2c9a10', arena_role: 'judge', arena_vendor: 'google', arena_target: 'design' }),
  wcard({ id: 't_p_v1', workstream: PERF, phase: 'verify-diff', status: 'running', title: '[verify:diff] panel', created_at: 130, workstream_mode: 'perf', panel_id: 'vp_3e91a7', panel_vendor: 'openai', pr: PR }),
  wcard({ id: 't_i_def', workstream: INV, phase: 'define', status: 'running', title: '[define] [investigate] Why do /cards cache misses spike?', created_at: 200, workstream_mode: 'investigate' }),
  wcard({ id: 't_r_imp', workstream: REF, phase: 'implement', status: 'running', title: '[implement] Extract scheduler', created_at: 300, workstream_mode: 'refactor' }),
  wcard({ id: 't_b_imp', workstream: BUG, phase: 'implement', status: 'running', title: '[implement] Fix login', created_at: 400, workstream_mode: 'bug' }),
]
const W5_WS = {
  [PERF]: { mode: 'perf', read_only: false, report_path: null, report_exists: false },
  [INV]: { mode: 'investigate', read_only: true, report_path: '/home/u/.hermes/plugin-data/factonio/runs/x/investigation.md', report_exists: false },
  [REF]: { mode: 'refactor', read_only: false, report_path: null, report_exists: false },
  [BUG]: { mode: 'bug', read_only: false, report_path: null, report_exists: false },
}
const W5_ARENAS = [arena({
  workstream: PERF,
  candidates: [{ ...cand('c1-anthropic', 'anthropic', 'done', true), task_id: 't_p_c1' }, { ...cand('c2-openai', 'openai', 'done', false), task_id: 't_p_c2' }],
  judge: { task_id: 't_p_j', status: 'running', vendor: 'google', model: 'google/gemini-3-pro', cross_vendor: true },
})]
const MAIN_DRAWERS = ['t_p_c1', 't_p_j', 't_i_def', 't_b_imp', 't_p_v1']

function readMain() {
  const p = renderPane({ cards: W5_CARDS, counts: {}, workstreams: W5_WS, arenas: W5_ARENAS }, [], MAIN_DRAWERS)
  const keys = (pred: (q: RecordedQuery) => boolean) => [...new Set(p.queries.filter(pred).map(q => q.key.join('/')))]
  const kind = (q: RecordedQuery) => String(q.key[1])
  return {
    sections: sectionsOf(p.tree, p.strips),
    drawers: Object.fromEntries(MAIN_DRAWERS.map(id => [id, readDrawer(p.tree, id)])),
    queries: { cards: keys(q => kind(q) === 'workstreams'), trail: keys(q => kind(q) === 'trail'), other: keys(q => !['workstreams', 'trail'].includes(kind(q))) },
  }
}
let mainCache: ReturnType<typeof readMain> | null = null
const main = () => (mainCache ??= readMain())
const section = (workstream: string): Section => must(main().sections[workstream], `section ${workstream}`)
const drawer = (id: string) => must(main().drawers[id], `drawer ${id}`)

const STATUSES = ['candidates_in_progress', 'ready_for_synthesis', 'judging', 'synthesized', 'needs_attention', 'degraded', 'blocked']
function statusCandidates(s: string): Rec[] {
  if (s === 'candidates_in_progress') return [cand('c1-anthropic', 'anthropic', 'running', false), cand('c2-openai', 'openai', 'todo', false)]
  if (s === 'needs_attention') return [cand('c1-anthropic', 'anthropic', 'done', false), cand('c2-openai', 'openai', 'blocked', false)]
  return [cand('c1-anthropic', 'anthropic', 'done', true), cand('c2-openai', 'openai', 'done', true)]
}
function statusJudge(s: string): Rec | null {
  if (s === 'candidates_in_progress' || s === 'blocked') return null
  return { task_id: 't_judge', status: s === 'synthesized' ? 'done' : 'running', vendor: s === 'degraded' ? 'openai' : 'google', model: 'm', cross_vendor: s !== 'degraded' }
}

/** One workstream per arena status, plus an investigation whose report is ready. */
function readStatuses() {
  const statusCards = STATUSES.map((s, i) => wcard({ id: `t_s_${i}`, workstream: `acme-api-arena-${s}`, phase: 'design', status: 'running', title: '[design] x', created_at: 500 + i }))
  const statusArenas = STATUSES.map(s => arena({
    workstream: `acme-api-arena-${s}`, status: s, arena_id: `ar_${s}`, candidates: statusCandidates(s), judge: statusJudge(s),
    advisories: s === 'judging' ? ['Judge waiting on canonical artifact'] : [],
  }))
  const p = renderPane({
    cards: [...statusCards, wcard({ id: 't_inv2', workstream: INV, phase: 'define', status: 'running', title: '[define] [investigate] q', created_at: 900 })],
    counts: {},
    workstreams: { [INV]: { mode: 'investigate', read_only: true, report_path: '/x/runs/inv/investigation.md', report_exists: true } },
    arenas: statusArenas,
  })
  const sections = sectionsOf(p.tree, p.strips)
  const prefix = 'acme-api-arena-'
  const statuses = Object.fromEntries(Object.entries(sections).filter(([t]) => t.startsWith(prefix)).map(([t, s]) => [t.slice(prefix.length), must(s.arena, `arena ${t}`)]))
  return { statuses, reportReady: must(sections[INV], 'investigation section') }
}

describe('sidebar workstream mode badges and the investigation report', () => {
  test('a non-feature expanded workstream header shows chevron, title and the quiet mode label', () => {
    const perf = section(PERF)
    expect(perf.headRow).toEqual(['fc-sb-ico fc-sb-chev', 'fc-sb-ws-label', 'fc-sb-mode fc-sb-mode--quiet'])
    expect(perf.mode).toEqual({ kind: 'perf', text: 'perf', title: 'Performance mode: benchmark checklist contract', icon: 'trend' })
    expect(perf.label).toBe('wave-5-desktop-ui workstream, active, perf mode')
    const ref = must(section(REF).mode)
    expect([ref.text, ref.icon]).toEqual(['refactor', null])
  })

  test('investigations keep read-only in the tooltip and accessible name and show the report state on the framing strip', () => {
    const inv = section(INV)
    const m = must(inv.mode)
    expect([m.text, m.icon]).toEqual(['investigate', 'eye'])
    expect(String(m.title)).toContain('read-only')
    expect(inv.report).toEqual({ tone: 'run', text: 'Report pending', button: null })
    expect(inv.label).toBe('cache-miss-spike workstream, active, investigate mode, read-only, report pending')
    expect(readStatuses().reportReady.report).toEqual({ tone: 'ok', text: 'Report ready', button: { text: 'Open report', title: 'Open investigation.md (read-only)' } })
  })

  test('bug and pre-workstream-mode workstreams stay unbadged', () => {
    const bug = section(BUG)
    expect([bug.mode, bug.report, bug.dataMode, bug.labelRow]).toEqual([null, null, null, ['fc-sb-ws-label']])
    expect(bug.label).toBe('fix-login workstream, active')
    const plain = firstSection(renderPane({ cards: [wcard({ id: 't_old', workstream: 'acme-api-old', phase: 'implement', status: 'running', title: '[implement] old' })], counts: {} }))
    expect([plain.mode, plain.arena, plain.label]).toEqual([null, null, 'acme-api-old workstream, active'])
  })

  test('adds no polling: the pane only queries /cards and /trail', () => {
    expect(main().queries).toEqual({ cards: ['factonio/workstreams/sess_demo'], trail: ['factonio/trail/200'], other: [] })
  })
})

describe('sidebar arena Inline Ledger', () => {
  test('framing + Arena above a Delivery Unit renders flat on first paint: no fold toggle to expand', () => {
    env.queryData = { cards: ready({ cards: W5_CARDS, counts: {}, workstreams: W5_WS, arenas: W5_ARENAS }), trail: ready({ decisions: [], summary: {} }) }
    const tree = mountPane({ focused: 'sess_demo' }).render()
    const frame = must(find(tree, n => n.props['className'] === 'fc-sb-frame' && find(n, byAttr('data-id', 't_p_def')) !== null), 'perf frame').node
    expect(find(tree, byAttr('data-action', 'toggle-frame'))).toBeNull()
    expect(findAll(frame, n => typeof n.props['data-id'] === 'string' && hasCls('fc-sb-lg-item')(n)).map(h => h.node.props['data-id'])).toEqual(['t_p_def', 't_p_c1', 't_p_c2', 't_p_j'])
    expect(find(frame, hasCls('fc-sb-arena-ledger'))).not.toBeNull()
  })

  test('the design arena is ONE ledger card after the Define row; its cards never render twice; the panel strip sits in the Code stage detail strip', () => {
    const perf = section(PERF)
    expect(perf.bodyOrder).toEqual(['fc-sb-frame', 'fc-sb-unit'])
    expect(perf.cardsOrder).toEqual(['fc-sb-frame', 'card:t_p_def', 'card:t_p_c1', 'card:t_p_c2', 'card:t_p_j', 'fc-sb-unit', 'fc-sb-detail', 'card:t_p_v1', 'fc-sb-panel-foot'])
    expect(perf.ledger.map(r => [r.id, r.role, r.name])).toEqual([['t_p_def', 'stage', 'Define'], ['t_p_c1', 'candidate', 'anthropic'], ['t_p_c2', 'candidate', 'openai'], ['t_p_j', 'judge', 'google']])
    expect(Object.keys(perf.cards)).toEqual(['t_p_v1'])
  })

  test('anatomy: <Target> · Arena, status pill and a text-labelled Re-check in the header; candidates then the judge', () => {
    const a = must(section(PERF).arena)
    expect([a.role, a.label]).toEqual(['group', 'Arena on design: judging. 1 of 2 candidate artifacts ready. Judge google running, cross-vendor.'])
    expect(a.headOrder).toEqual(['fc-sb-ledger-title', 'fc-sb-lpill', 'fc-sb-btn fc-sb-ghost'])
    expect([a.title, a.topic, a.recheck, a.rawIds]).toEqual(['Design · Arena', 'Arena · Sidebar layout', 'Re-check', []])
    expect(a.tag).toEqual({ text: 'judging · 1/2', tone: 'run', title: 'Status: judging · 1 of 2 candidate artifacts ready' })
    expect(a.rows.map(r => [r.role, r.name, r.model, r.tone, r.dur])).toEqual([
      ['candidate', 'anthropic', 'm', 'ok', '—'], ['candidate', 'openai', 'm', 'warn', 'no artifact'], ['judge', 'google', 'gemini-3-pro', 'run', '—'],
    ])
    expect(must(a.rows[0]).title).toBe('Candidate c1-anthropic · anthropic/m: done, artifact ready')
    expect(must(a.rows[2]).title).toBe('Judge · google/gemini-3-pro: running, cross-vendor')
    expect(a.callout).toBeNull()
  })

  test('every arena status has its pill, tone and callout', () => {
    const { statuses } = readStatuses()
    const expected: Record<string, [string, string, [string, string | null] | null]> = {
      candidates_in_progress: ['0/2 ready', 'run', null],
      ready_for_synthesis: ['ready · 2/2', 'run', null],
      judging: ['judging · 2/2', 'run', ['advisory', 'warn']],
      synthesized: ['synthesized · 2/2', 'ok', null],
      needs_attention: ['0/2 · 1 failed', 'bad', ['advisory', 'warn']],
      degraded: ['degraded · 2/2', 'warn', ['degraded', 'warn']],
      blocked: ['blocked · 2/2', 'bad', ['blocked', null]],
    }
    expect(Object.keys(statuses).sort()).toEqual(Object.keys(expected).sort())
    for (const [status, [label, tone, callout]] of Object.entries(expected)) {
      const a = must(statuses[status])
      expect([status, a.tag.text, a.tag.tone, a.status]).toEqual([status, label, tone, status])
      expect(String(a.tag.title)).toStartWith(`Status: ${status} · `)
      expect([status, a.callout === null ? null : [a.callout.kind, a.callout.tone]]).toEqual([status, callout])
      if (a.callout !== null) expect(a.callout.role).toBe('note')
    }
    expect(must(must(statuses['judging']).callout).text).toContain('Judge waiting on canonical artifact')
    expect(must(must(statuses['needs_attention']).callout).text).toContain('A candidate needs attention before the judge can run.')
    expect(must(must(statuses['blocked']).callout).text).toContain('The arena cannot reach a judge.')
  })

  test('rows never rely on hue alone: same-vendor judge, missing artifacts, failures and queued candidates', () => {
    const { statuses } = readStatuses()
    const degraded = must(statuses['degraded'])
    const judge = must(degraded.rows.at(-1))
    expect([judge.role, judge.same, judge.name]).toEqual(['judge', true, 'openai'])
    expect(String(degraded.label)).toContain('same vendor as a candidate')
    expect(must(statuses['needs_attention']).rows.slice(0, 2).map(r => [r.tone, r.dur, r.note])).toEqual([['warn', 'no artifact', 'true'], ['bad', 'failed', 'true']])
    expect(must(statuses['candidates_in_progress']).rows.map(r => [r.tone, r.dur])).toEqual([['run', '—'], ['wait', 'waiting']])
    expect(String(must(statuses['blocked']).label).endsWith('No judge yet.')).toBe(true)
  })
})

describe('sidebar arena drawers', () => {
  test('arena drawers list mode, model, arena, role, candidates and judge', () => {
    const d = drawer('t_p_c1')
    expect(d.order.slice(0, 6)).toEqual(['mode', 'model', 'arena', 'role', 'candidates', 'judge'])
    expect(d.labels.slice(0, 6)).toEqual(['Mode', 'Model', 'Arena', 'Role', 'Candidates', 'Judge'])
    expect(d.fields['arena']).toBe('ar_7f2c9a10 design judging')
    expect(d.tags['arena']).toEqual([{ text: 'judging', tone: 'info' }])
    expect(d.fields['role']).toBe('candidate · c1-anthropic')
    expect(must(d.chips['candidates']).map(c => c.text)).toEqual(['anthropic', 'openai'])
    expect(d.chips['judge']).toEqual([{ text: 'judge · google', run: 'running', cross: 'true', icon: 'spin' }])
    expect(drawer('t_p_j').fields['role']).toBe('judge')
    // Panel lanes keep their panel rows after Mode / Model; no arena rows.
    expect(drawer('t_p_v1').order.slice(0, 4)).toEqual(['mode', 'model', 'panel', 'lane'])
  })

  test('drawers show the mode pill without a suffix and the investigation report basename', () => {
    const inv = drawer('t_i_def')
    expect(inv.order.slice(0, 3)).toEqual(['mode', 'report', 'model'])
    expect(inv.modePill).toEqual({ kind: 'investigate', ro: false })
    expect(inv.tags['mode']).toEqual([{ text: 'read-only', tone: 'warn' }])
    expect(inv.tags['report']).toEqual([{ text: 'pending', tone: null }])
    expect(inv.fields['report']).toBe('pending investigation.md')
    expect(inv.reportTitle).toBe('investigation.md')
    expect(drawer('t_p_c1').modePill).toEqual({ kind: 'perf', ro: false })
    // The drawer's refactor mode pill drops the misleading refresh glyph; perf keeps its trend icon.
    const pills = (id: string) => { const p = renderPane({ cards: W5_CARDS, counts: {}, workstreams: W5_WS, arenas: W5_ARENAS }, [], [id]); return iconOf(within(must(find(p.tree, n => n.type === 'dl'), 'drawer').node, hasCls('fc-sb-mode'), 'mode pill')) }
    expect([pills('t_r_imp'), pills('t_p_c1')]).toEqual([null, 'trend'])
    const bug = drawer('t_b_imp')
    expect([bug.fields['mode'], bug.modePill]).toEqual(['bug', null])
    expect(bug.order).not.toContain('report')
    const p = renderPane({ cards: [wcard({ id: 't_old', workstream: 'acme-api-old', phase: 'implement', status: 'running', title: '[implement] old' })], counts: {} }, [], ['t_old'])
    expect(readDrawer(p.tree, 't_old').order).not.toContain('mode')
  })
})

describe('pre-PR workstream header', () => {
  const SLUG = 'omnim-ai-factonio-sidebar-framing-inline-l'
  const head = (data: Rec) => {
    const p = renderPane(data)
    const sec = must(find(p.tree, n => n.type === 'section'), 'section').node
    const label = within(sec, hasCls('fc-sb-ws-label'), 'label')
    const toggle = within(sec, byAttr('data-action', 'toggle-ws'), 'toggle')
    return { text: normText(label), human: opt(label.props['data-human-name']), title: toggle.props['title'], aria: sec.props['aria-label'] }
  }
  const def = wcard({ id: 't_f_def', workstream: SLUG, phase: 'define', status: 'running', title: '[define] [arena:anthropic] Sidebar framing inline ledger', created_at: 10 })

  test('an older backend (no repo anywhere) shows the clean framing topic, never the raw truncated slug', () => {
    expect(head({ cards: [def], counts: {} })).toEqual({ text: 'Sidebar framing inline ledger', human: null, title: `Sidebar framing inline ledger · ${SLUG}`, aria: 'Sidebar framing inline ledger workstream, active' })
  })

  test('the arena repo strips <owner>-<repo>- before a PR exists, and its title names the hard-truncated tail', () => {
    const ar = arena({ workstream: SLUG, arena_id: 'ar_0a1b2c3d', title: 'Sidebar framing inline ledger', repo: 'Omnim-AI/factonio', candidates: [], judge: null })
    expect(head({ cards: [def], counts: {}, arenas: [ar] })).toEqual({ text: 'Sidebar framing inline ledger', human: null, title: `Sidebar framing inline ledger · ${SLUG} · factonio`, aria: 'Sidebar framing inline ledger workstream, active' })
  })

  test('workstreams[ws].repo and local_target.repo strip the prefix; a served display_name stays the human name', () => {
    const ws = 'omnim-ai-factonio-wave-5-desktop-ui'
    const card = wcard({ id: 't_w', workstream: ws, phase: 'define', status: 'running', title: '[define] wave 5 desktop UI parity work', created_at: 10 })
    expect(head({ cards: [card], counts: {}, workstreams: { [ws]: { repo: GH } } }).text).toBe('wave-5-desktop-ui')
    expect(head({ cards: [{ ...card, local_target: { repo: GH, branch: 'feat/x' } }], counts: {} }).text).toBe('wave-5-desktop-ui')
    expect(head({ cards: [def], counts: {}, workstreams: { [SLUG]: { display_name: 'Inline ledger' } } })).toMatchObject({ text: 'Inline ledger', human: 'true' })
  })

  test('each workstream strips only its own repo prefix, never an overlapping sibling repo', () => {
    const w = (id: string, workstream: string) => wcard({ id, workstream, phase: 'define', status: 'running', title: '[define] alpha', created_at: 10 })
    const p = renderPane({ cards: [w('t_ab', 'acme-a-b-x'), w('t_a', 'acme-a-b-task')], counts: {}, workstreams: { 'acme-a-b-x': { repo: 'acme/a-b' }, 'acme-a-b-task': { repo: 'acme/a' } } })
    expect(findAll(p.tree, hasCls('fc-sb-ws-label')).map(h => normText(h.node)).sort()).toEqual(['b-task', 'x'])
  })
})

describe('sidebar on an older backend without workstreams or arenas', () => {
  const LEG = 'omnim-ai-factonio-legacy-arena'
  const LEG2 = 'omnim-ai-factonio-legacy-trail'
  const legacy = () => {
    const cards = [
      wcard({ id: 't_l_c1', tenant: LEG, phase: 'define', status: 'done', title: '[define] cand', created_at: 10, workstream_kind: 'refactor', arena_id: 'ar_legacy01', arena_role: 'candidate', arena_slot: 'c1-anthropic', arena_vendor: 'anthropic', arena_target: 'define' }),
      wcard({ id: 't_l_c2', tenant: LEG, phase: 'define', status: 'running', title: '[define] cand', created_at: 11, arena_id: 'ar_legacy01', arena_role: 'candidate', arena_slot: 'c2-openai', arena_vendor: 'openai', arena_target: 'define' }),
      wcard({ id: 't_l_t', tenant: LEG2, phase: 'define', status: 'running', title: '[define] x', created_at: 12 }),
    ]
    // Pre-rename wire: `tenant`, `workstream_kind` and start_workstream evidence `kind` (read-only fallbacks).
    const rows = [{ id: 'd_l1', ts: '2026-11-27T10:00:00Z', tenant: LEG2, decision: 'start_workstream', phase: 'define', evidence: { kind: 'investigate', read_only: true } }]
    const p = renderPane({ cards, counts: {} }, rows, ['t_l_c1'])
    return { sections: sectionsOf(p.tree, p.strips), drawer: readDrawer(p.tree, 't_l_c1') }
  }

  test('modes come from card workstream_mode and start_workstream rows; the arena is rebuilt from card tags', () => {
    const leg = legacy()
    const ws = must(leg.sections[LEG])
    expect(must(ws.mode).kind).toBe('refactor')
    expect(ws.bodyOrder).toEqual(['fc-sb-frame'])
    expect(ws.cardsOrder).toEqual(['fc-sb-frame', 'card:t_l_c1', 'card:t_l_c2'])
    const a = must(ws.arena)
    expect([a.status, a.title, a.tag.text, a.tag.tone]).toEqual(['legacy', 'Define · Arena', '1/2 done', 'run'])
    expect(a.tag.title).toBe('Older backend: rebuilt from card tags; arena status and artifact readiness unknown · 1 of 2 candidate cards done')
    expect(a.rows.map(r => [r.id, r.role, r.name])).toEqual([['t_l_c1', 'candidate', 'anthropic'], ['t_l_c2', 'candidate', 'openai']])
    expect(a.callout).toBeNull()
    const trail = must(leg.sections[LEG2])
    expect([must(trail.mode).kind, must(trail.report).text]).toEqual(['investigate', 'Report pending'])
    expect(leg.drawer.order.slice(0, 4)).toEqual(['mode', 'model', 'arena', 'role'])
    expect(leg.drawer.order).not.toContain('candidates')
    expect(leg.drawer.fields['arena']).toBe('ar_legacy01 define')
  })
})

describe('sidebar private barrier', () => {
  test('barrier strings in every workstream-mode and arena input never reach the rendered sidebar, text or attributes', () => {
    const HT = 'omnim-ai-factonio-barrier'
    const p = renderPane({
      cards: [wcard({ id: 't_h1', workstream: HT, phase: 'define', status: 'running', title: '[define] x', created_at: 10, arena_id: 'ar_bar01', arena_role: 'candidate', arena_slot: 'holdout-slot', arena_vendor: 'holdout', arena_target: 'define' })],
      counts: {},
      workstreams: { [HT]: { mode: 'investigate', read_only: true, report_path: '/runs/holdout/investigation.md', report_exists: true } },
      arenas: [arena({ workstream: HT, arena_id: 'ar_bar01', title: 'holdout title', advisories: ['Read holdout/scenario-1.md'], candidates: [cand('holdout-c1', 'anthropic', 'done', true)], judge: { task_id: 't_j', status: 'running', vendor: 'holdout', model: 'holdout/m', cross_vendor: true } })],
    }, [{ id: 'd_h1', ts: '2026-11-27T10:00:00Z', workstream: HT, decision: 'arena_synthesis', phase: 'define', result: 'synthesized', evidence: { arena_id: 'ar_bar01', holdout_files: 4, note: 'holdout/x' } }], ['t_h1'])
    expect(barrierStrings(p.tree)).toEqual([])
    const toggle = find(p.tree, byAttr('data-action', 'toggle-trail'))
    let tree = p.tree
    if (toggle !== null) {
      fire(toggle)
      tree = p.m.render()
    }
    expect(barrierStrings(tree)).toEqual([])
    const sec = readSection(must(find(tree, n => n.type === 'section'), 'section').node, p.strips)
    expect([must(sec.report).text, must(sec.arena).callout]).toEqual(['Report ready', null])
    // The tagged card is not one of the API arena's (barrier-scrubbed) participants, so it stays a stage row.
    expect(sec.ledger.map(r => [r.id, r.role, r.name])).toEqual([['t_h1', 'stage', 'Investigate'], [null, 'candidate', 'anthropic'], [null, 'judge', 'unknown']])
  })

  test('the sidebar trail strip reuses evidence pills with warn / info tones and drops barrier keys', () => {
    const ST = 'omnim-ai-factonio-strip-chips'
    const p = renderPane({ cards: [wcard({ id: 't_st', workstream: ST, phase: 'define', status: 'running', title: '[define] x' })], counts: {} },
      [{ id: 'd_st1', ts: '2026-11-27T10:00:00Z', workstream: ST, decision: 'start_workstream', phase: 'define', result: 'spawned', evidence: { mode: 'investigate', read_only: true, holdout_dir: '/x' } }])
    fire(find(p.tree, byAttr('data-action', 'toggle-trail')))
    const tree = p.m.render()
    const chips = findAll(tree, n => n.props['className'] === 'fc-sb-chip').map(h => ({ ev: h.node.props['data-ev'], text: normText(h.node), tone: opt(h.node.props['data-tone']) }))
    expect(chips).toEqual([{ ev: 'mode', text: 'mode investigate', tone: 'info' }, { ev: 'read_only', text: 'read-only', tone: 'warn' }])
    expect(barrierStrings(tree)).toEqual([])
  })
})

// --- dashboard ------------------------------------------------------------------------------------

const REPO_DEFAULTS = { merge_policy: 'auto', publish_policy: 'ask', max_retries: 3, design_provider: 'hermes', design_approval: 'ask' }
const REPO_A = { slug: 'tozes-factonio', repo: 'tozes/factonio', forge: 'github', host: null, url: 'https://github.com/tozes/factonio', path: '/home/tozes/dev/factonio', default_branch: 'main', merge_policy: 'auto', publish_policy: 'auto', max_retries: 3, design_provider: null, design_approval: null, effective_design_provider: 'hermes', effective_design_approval: 'ask', resolved_design_provider: 'hermes', has_required_checks: false, models: {}, generated_rebuild_command: null }
const REPO_B = { slug: 'acme-web-dashboard', repo: 'acme/web-dashboard', forge: 'github', host: null, url: 'https://github.com/acme/web-dashboard', path: '/home/tozes/workspace/projects/acme-web-dashboard', default_branch: 'develop', merge_policy: 'ask', publish_policy: 'ask', max_retries: 5, design_provider: 'hermes', design_approval: 'auto', effective_design_provider: 'hermes', effective_design_approval: 'auto', resolved_design_provider: 'hermes', has_required_checks: true, models: {}, generated_rebuild_command: ['bun', 'run', 'build:desktop'] }
const FULL_HARNESS = { present: true, mode: 'full', required_hooks: 4, optional_hooks: 1, invariant_hooks: 2, visual_diff_hooks: 2, frozen_visual_hooks: 1, has_manifest_error: false }
const REPOS = [
  { ...REPO_A, slug: 'omnim-ai-factonio', repo: GH, url: `https://github.com/${GH}`, harness: FULL_HARNESS },
  { ...REPO_B, slug: 'acme-api', repo: 'acme/api', url: 'https://github.com/acme/api', harness: { ...FULL_HARNESS, mode: 'verify_md_only', required_hooks: 0, optional_hooks: 0, frozen_visual_hooks: 0 } },
  { ...REPO_A, slug: 'acme-web', repo: 'acme/web', harness: { ...FULL_HARNESS, has_manifest_error: true } },
  { ...REPO_B, slug: 'acme-cli', repo: 'acme/cli', harness: { present: false, mode: 'absent', required_hooks: 0, optional_hooks: 0, invariant_hooks: 0, visual_diff_hooks: 0, frozen_visual_hooks: 0, has_manifest_error: false } },
  { ...REPO_A, slug: 'acme-old', repo: 'acme/old' },
]
const TW = PERF
const TI = INV
const row = (id: string, ts: string, o: Rec): Rec => ({ id, ts, actor: 'orchestrator', repo_slug: 'omnim-ai-factonio', why: '', result: 'recorded', is_superseded: false, superseded_by: [], supersedes_id: null, card_id: null, ...o })
const DECISIONS = [
  row('d_w01', '2026-11-27T10:00:00.000000+00:00', { workstream: TW, decision: 'start_workstream', phase: 'define', result: 'spawned', evidence: { mode: 'perf', read_only: false } }),
  row('d_w02', '2026-11-27T10:05:00.000000+00:00', { workstream: TI, decision: 'start_workstream', phase: 'define', result: 'spawned', evidence: { mode: 'investigate', read_only: true } }),
  row('d_w03', '2026-11-27T10:10:00.000000+00:00', { workstream: TW, decision: 'arena_synthesis', phase: 'design', result: 'synthesized', evidence: { arena_id: 'ar_7f2c9a10', target: 'design', candidates: [{ vendor: 'anthropic' }, { vendor: 'openai' }], judge_vendor: 'google', holdout_files: 3 } }),
  row('d_w04', '2026-11-27T10:15:00.000000+00:00', { workstream: TW, decision: 'issue_intake_triage', phase: 'intake', result: 'stop_the_line', evidence: { repo: GH, issue_numbers: [412, 413], counts: { stop_the_line: 1 }, stop_the_line: [412], actionable: [] } }),
  row('d_w05', '2026-11-27T10:20:00.000000+00:00', { workstream: TW, decision: 'issue_intake_verify_fix', phase: 'intake', result: 'verified_fix', evidence: { issue_number: 412, verdict: 'verified_fix', note: 'see holdout/s1' } }),
  row('d_w06', '2026-11-27T10:25:00.000000+00:00', { workstream: TW, decision: 'harness_audit', phase: 'harness', result: 'doc_drift', evidence: { drifted: true } }),
  row('d_w07', '2026-11-27T10:30:00.000000+00:00', { workstream: TW, decision: 'skill_eval', phase: 'eval', actor: 'eval', result: 'decided', evidence: { eval_phase: 'define', winner: 'B', winner_label: 'define-v3', verdict: 'B', decided_by: 'judge', disqualified: [] } }),
  row('d_w08', '2026-11-27T10:35:00.000000+00:00', { workstream: TW, decision: 'skill_eval', phase: 'eval', actor: 'eval', result: 'no_winner', evidence: { eval_phase: 'verify', winner: 'none', disqualified: ['A', 'B'] } }),
  row('d_w09', '2026-11-27T10:40:00.000000+00:00', { workstream: TI, decision: 'spawn_implement', phase: 'implement', result: 'flaky', evidence: {} }),
]

function mountDashboard(tab: string, decisions: readonly Rec[] = DECISIONS): Mounted {
  const summary = { total: decisions.length, active: decisions.length, superseded: 0, by_workstream: { [TW]: 7, [TI]: 2 } }
  env.queryData = { repos: ready({ repos: REPOS, defaults: REPO_DEFAULTS }), trail: ready({ decisions, summary }) }
  return mountPage(tab)
}

function readBadge(td: unknown) {
  const b = find(td, hasCls('fc-harness'))?.node
  if (b === undefined) return null
  const k = find(b, hasCls('fc-harness-k'))?.node
  return { state: b.props['data-state'], text: normText(within(b, hasCls('fc-harness-t'), 'badge text')), key: k === undefined ? null : normText(k), icon: iconOf(b) }
}

function readRepoRow(tr: HostNode) {
  const tds = kidsOf(tr).filter(isHostNode)
  const first = must(tds[0], 'first cell')
  const last = must(tds.at(-1), 'actions cell')
  return { cells: tds.length, firstCell: childClasses(first), actions: childClasses(within(last, hasCls('fc-act-btns'), 'action buttons')), badge: readBadge(last) }
}

describe('dashboard repository harness badge', () => {
  test('the harness pill is the Audit toggle in the actions cell; legacy repositories render none', () => {
    const tree = mountDashboard('repositories').render()
    const tbl = must(find(tree, n => n.type === 'table' && classOf(n).includes('fc-repos')), 'repositories table').node
    expect([findAll(tbl, n => n.type === 'col').length, findAll(tbl, n => n.type === 'th').length]).toEqual([7, 7])
    const r = Object.fromEntries(findAll(tbl, n => n.type === 'tr' && Boolean(n.props['data-slug'])).map(h => [String(h.node.props['data-slug']), readRepoRow(h.node)]))
    expect(Object.keys(r)).toEqual(['omnim-ai-factonio', 'acme-api', 'acme-web', 'acme-cli', 'acme-old'])
    for (const [slug, x] of Object.entries(r)) expect([slug, x.cells]).toEqual([slug, 7])
    const om = must(r['omnim-ai-factonio'])
    expect(om.firstCell).toEqual(['fc-trunc fc-repo-name', 'fc-trunc fc-repo-forge', 'fc-trunc fc-repo-path'])
    expect(om.actions).toEqual(['fc-harness', 'fc-btn fc-btn--s'])
    expect(om.badge).toEqual({ state: 'ok', key: 'harness', text: '5 hooks · 1 frozen', icon: 'shieldOk' })
    const badge = (slug: string) => must(must(r[slug]).badge, `${slug} badge`)
    expect([badge('acme-api').text, badge('acme-api').icon]).toEqual(['md only', 'shieldOk'])
    expect([badge('acme-web').state, badge('acme-web').icon]).toEqual(['error', 'attention'])
    expect([badge('acme-cli').state, badge('acme-cli').key, badge('acme-cli').icon]).toEqual(['absent', null, 'shield'])
    const old = must(r['acme-old'])
    expect(old.badge).toBeNull()
    expect(old.actions).toEqual(['fc-btn fc-btn--s', 'fc-btn fc-btn--s'])
  })
})

// Decision Trail readers (`/factonio?tab=decisions`).
const trailSection = (tree: unknown): HostNode => must(find(tree, n => n.type === 'section' && n.props['aria-labelledby'] === 'fc-trail-h'), 'Decision Trail').node
const trailSelectNode = (tree: unknown, filter: string): HostNode =>
  within(trailSection(tree), n => n.type === 'select' && n.props['data-filter'] === filter, `${filter} filter`)
function trailSelect(m: Mounted, tree: unknown, filter: string, value: string): unknown {
  const onChange = trailSelectNode(tree, filter).props['onChange'] as (e: { target: { value: string } }) => void
  onChange({ target: { value } })
  return m.render()
}
const optionsOf = (n: HostNode) => findAll(n, x => x.type === 'option').map(o => [o.node.props['value'], normText(o.node)])
const phaseGroups = (tree: unknown) => findAll(trailSelectNode(tree, 'phase'), n => n.type === 'optgroup').map(g => [
  g.node.props['label'], findAll(g.node, n => n.type === 'option').map(o => [o.node.props['value'], normText(o.node), Boolean(o.node.props['disabled'])]),
])
const readPill = (p: HostNode) => ({ ev: p.props['data-ev'], text: normText(p), tone: opt(p.props['data-tone']), href: opt(p.props['href']) })
function readTrailRow(r: HostNode) {
  const main = within(r, hasCls('fc-dh-main'), 'row main')
  const res = within(main, hasCls('fc-dh-result'), 'row result')
  return {
    id: String(r.props['data-id']),
    actor: within(main, hasCls('fc-dh-actor'), 'row actor').props['data-actor'],
    result: normText(res),
    tone: opt(res.props['data-tone']),
    pills: findAll(main, n => hasCls('fc-chip')(n) && Boolean(n.props['data-ev'])).map(h => readPill(h.node)),
  }
}
const trailRows = (tree: unknown) => findAll(trailSection(tree), hasCls('fc-dh-row')).map(h => readTrailRow(h.node))
const wsPill = (r: ReturnType<typeof readTrailRow>): unknown => r.pills.find(p => p.ev === 'workstream')?.text ?? null

describe('dashboard Decision Trail: 12-phase bar, workstream modes and workflow-event tones', () => {
  test('the phase filter groups Delivery, Factory and Signals, disabling empty phases', () => {
    const tree = mountDashboard('decisions').render()
    expect(phaseGroups(tree)).toEqual([
      ['Delivery', [['define', 'define (2)', false], ['design', 'design (1)', false], ['build', 'build (1)', false], ['verify', 'verify (0)', true], ['publish', 'publish (0)', true], ['gate', 'gate (0)', true], ['merge', 'merge (0)', true]]],
      ['Factory', [['intake', 'intake (2)', false], ['harness', 'harness (1)', false], ['eval', 'eval (2)', false]]],
      ['Signals', [['escape', 'escape (0)', true], ['watchdog', 'watchdog (0)', true]]],
    ])
    expect(optionsOf(trailSelectNode(tree, 'workstream')).slice(1)).toEqual([
      ['omnim-ai-factonio-cache-miss-spike', 'cache-miss-spike · investigate · read-only'],
      ['omnim-ai-factonio-wave-5-desktop-ui', 'wave-5-desktop-ui · perf'],
    ])
  })

  test('rows show the eval actor, linked issues and at most three pills plus an inspector count', () => {
    const rows = Object.fromEntries(trailRows(mountDashboard('decisions').render()).map(r => [r.id, r]))
    expect(must(rows['d_w07']).actor).toBe('eval')
    expect(must(must(rows['d_w05']).pills[0]).href).toBe('https://github.com/omnim-ai/factonio/issues/412')
    expect(must(rows['d_w03']).pills.map(p => p.ev)).toEqual(['arena_id', 'target', 'candidates', 'more'])
  })

  test('workstream pills carry the mode except on start_workstream rows; empty filters name the mode', () => {
    const m = mountDashboard('decisions')
    let tree = trailSelect(m, m.render(), 'phase', 'eval')
    const evalRows = trailRows(tree)
    expect(evalRows.map(r => r.id)).toEqual(['d_w08', 'd_w07'])
    expect(evalRows.map(wsPill)).toEqual(['ws wave-5-desktop-ui perf', 'ws wave-5-desktop-ui perf'])
    tree = trailSelect(m, tree, 'phase', 'define')
    expect(Object.fromEntries(trailRows(tree).map(r => [r.id, wsPill(r)]))).toEqual({ d_w02: 'ws cache-miss-spike', d_w01: 'ws wave-5-desktop-ui' })
    tree = trailSelect(m, trailSelect(m, tree, 'workstream', TI), 'phase', 'eval')
    const box = within(trailSection(tree), n => n.props['className'] === 'fc-trail-state', 'empty state')
    expect(findAll(box, hasCls('fc-chip')).map(h => normText(h.node))).toEqual(['preset: Key Decisions', 'workstream cache-miss-spike investigate', 'phase eval'])
    expect(barrierStrings(tree)).toEqual([])
    fire(find(trailSection(tree), n => n.type === 'button' && n.props['data-action'] === 'clear'))
    expect(barrierStrings(m.render())).toEqual([])
  })

  test('workflow-event result codes map to ok / bad / warn / info tones', () => {
    const codes = ['synthesized', 'verified_fix', 'decided', 'clean', 'stop_the_line', 'fix_incomplete', 'no_winner', 'proof_failed', 'product_regression', 'flaky', 'not_reproduced', 'tie', 'harness_gap', 'doc_drift', 'actionable', 'no_action']
    const decisions = codes.map((r, i) => row(`d_t${i}`, `2026-11-26T10:${String(i).padStart(2, '0')}:00Z`, { workstream: TW, decision: 'wave5_result', phase: 'eval', result: r, evidence: {} }))
    const tones = Object.fromEntries(trailRows(mountDashboard('decisions', decisions).render()).map(r => [r.result, r.tone]))
    expect(tones).toEqual({
      synthesized: 'ok', verified_fix: 'ok', decided: 'ok', clean: 'ok',
      stop_the_line: 'bad', fix_incomplete: 'bad', no_winner: 'bad', proof_failed: 'bad', product_regression: 'bad',
      flaky: 'warn', not_reproduced: 'warn', tie: 'warn', harness_gap: 'warn', doc_drift: 'warn',
      actionable: 'info', no_action: 'info',
    })
  })
})
