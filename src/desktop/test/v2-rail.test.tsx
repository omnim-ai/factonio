// The session watch rail (`/v2/workstreams` + `/v2/inbox` scoped to the focused session): unit disclosure rows that
// open their Signal Spine in place (two columns from 560px), live framing and the no-session state; the Beacon's
// global Inbox popover and the `::your-turn` card kept in step with the Inbox. No JSX: views load after ./harness
// mocks the jsx-runtime.
import { afterEach, describe, expect, spyOn, test } from 'bun:test'
import type { QueryKey, UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import type { Storage } from './harness'
import { byAttr, env, find, findAll, fire, get, hasCls, keydown, makeStorage, mountArea, must, normText, patchHost, registerPlugin, setLocation, Hooks, expand, tick } from './harness'

const { beaconTitle } = await import('../views/ambient/Beacon')
const { liveSeconds } = await import('../views/rail/railData')
const { readRailFocus, revealItem } = await import('../api/host')
const { focusInside } = await import('../views/rail/NeedsStack')
const { STYLES } = await import('../styles/styles')
const { WATERMARK_MASK } = await import('../styles/watermark.generated')

type Rec = Record<string, unknown>
type Opts = UseQueryOptions<unknown>

const S = 'sess_rail'
const CAPS = ['v2_events', 'v2_inbox', 'v2_workstreams', 'v2_refresh']
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

const TAXONOMY = {
  version: '1', decision_types: [], categories: [], phases: [], workstream_statuses: [],
  // Served like the backend: the framing stage first, then the four unit stages a spine names (S1).
  stages: [{ code: 'framing', label: 'Define / Design' }, { code: 'build', label: 'Build' }, { code: 'mechanical_verification', label: 'Mechanical Verification' }, { code: 'ai_verification', label: 'AI Verification' }, { code: 'merge_gate', label: 'Merge Gate' }],
  inbox_kinds: [{ code: 'land_change', label: 'Ready to land' }, { code: 'approve_design', label: 'Approve design' }, { code: 'review_rejection', label: 'Review rejection' }],
  card_phases: [{ code: 'build', label: 'Build' }, { code: 'verify-code', label: 'Code Check' }, { code: 'verify-behavior', label: 'Behavior Check' }],
  results: [{ code: 'pass', label: 'Pass', tone: 'ok' }, { code: 'reject', label: 'Reject', tone: 'bad' }],
}
const BADGE: Rec = { merged: 'Merged', queued: 'Queued', running: 'Running', gate_wait: 'Waiting on CI' }
const unit = (key: string, state: string, title = `Unit ${key}`, o: Rec = {}) => ({
  key, title, state, spine: ['pass', 'pass', state === 'running' ? 'running' : 'pending', 'pending'], badge: BADGE[state] ?? state, tone: 'info',
  change: null, featured_stage: state === 'running' ? 'ai_verification' : 'merge_gate', ...o,
})
const ws = (workstream: string, status: string, units: Rec[], o: Rec = {}) => ({
  workstream, title: `WS ${workstream}`, repo: 'acme', mode: 'feature', status, status_label: status === 'needs_you' ? 'Needs you' : status, tone: 'warn',
  framing: { define: 'done', design: 'done' }, planned_units: units.length, done_units: 0, running_count: 0, needs_you_count: 0,
  latest_activity_ms: 1, created_ms: 1, version: 'v', units, ...o,
})
const MERGED = [unit('m1', 'merged'), unit('m2', 'merged'), unit('m3', 'merged')]
const WORKSTREAMS = {
  scope: 'session', next_cursor: null, has_more: false, total_count: 3, counts: { needs_you: 1, attention: 0, in_progress: 1, waiting: 0, done: 1 },
  workstreams: [
    ws('alpha', 'needs_you', [unit('pr:1', 'gate_wait', 'Land me', { change: { forge: 'github', change_id: 41, url: null, head_sha: null } }), unit('pr:2', 'running', 'Busy one')]),
    ws('beta', 'in_progress', [...MERGED, unit('pr:9', 'queued')]),
    ws('gamma', 'done', [unit('m4', 'merged'), unit('m5', 'merged')]),
  ],
}
const item = (id: string, kind: string, needs: boolean, o: Rec = {}) => ({
  id, kind, needs_you: needs, title: `Item ${id}`, sentence: 's', context: `ctx ${id}`, workstream: 'alpha', unit_key: 'pr:1', repo: 'acme',
  card_id: null, created_ms: 1, deep_link: '/v2/workstreams/alpha', actions: [], ...o,
})
const LAND = {
  kind: 'land_change', label: 'Land #41', consequence_label: 'Squash-merges #41.', enabled: true, disabled_reason: null, endpoint: '/v2/land', method: 'POST',
  pins: { expected_head_sha: 'abcdef1234567890' }, inputs: [], confirmation: 'hold_or_sha', accepts_idempotency_key: true,
}
const SESSION_INBOX = { scope: 'session', version: 'i', summary: { need_you_count: 2, running_count: 1, preview: [], outside_need_you_count: 3 }, items: [item('land:1', 'land_change', true, { actions: [LAND] }), item('design:a', 'approve_design', true, { unit_key: null }), item('fyi:1', 'land_change', false)] }
const status = (attention: unknown, caps: string[] = CAPS) => ({ ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: caps, attention })
const ATT = (need: number) => ({ need_you_count: need, running_count: 1, preview: [] })
const stage = (code: string, label: string, status: string, started_ms: number | null = null, ended_ms: number | null = null) => ({ stage: code, label, status, started_ms, ended_ms })
const card = (id: string, phase: string, status: string, verdict: string | null, model: string, o: Rec = {}) => ({
  id, phase, title: `Card ${id}`, status, verdict, vendor: 'acme', model_short: model, active_seconds: 30, anchor_epoch_ms: null, panel_id: null, ...o,
})
const check = (group: string, name: string, state: string, o: Rec = {}) => ({ group, name, state, url: null, repro_command: null, duration_seconds: null, ...o })
const DETAIL_UNIT = { panel: null, countersign: null, actions: [], fast_path: false, retry: null, wall_seconds: 10, anchor_epoch_ms: null, live_anchors_ms: [] }
const DETAIL = (anchorMs: number, o: Rec = {}) => ({
  ...ws('alpha', 'needs_you', []), arenas: [], actions: [], framing_cards: [], audit_count: 0,
  units: [
    { ...unit('pr:1', 'gate_wait', 'Land me'), ...DETAIL_UNIT, badge: 'Ready', tone: 'warn', active_seconds: 10,
      change: { forge: 'github', change_id: 41, url: 'https://github.com/acme/x/pull/41', head_sha: 'abcdef1234567890' },
      checks: [check('harness', 'h1', 'pass'), check('harness', 'h2', 'pass'), check('ci', 'lint', 'pass'), check('ci', 'e2e', 'running'), check('ci', 'unit', 'fail', { url: 'https://ci.example/run/7', duration_seconds: 75 })],
      merge_gate: { state: 'running', method: 'squash', head_sha: 'abcdef1234567890', snapshot_ms: null, stale: false, cells: [
        { key: 'ci', label: 'CI', state: 'info', value: 'Running' }, { key: 'reviews', label: 'Reviews', state: 'ok', value: 'Approved' }, { key: 'branch', label: 'Branch', state: 'ok', value: 'Up to date' }] },
      rounds: [
        { index: 1, started_ms: 0, ended_ms: 1, duration_seconds: 414, verdicts: { 'verify-code': 'reject' }, cards: [card('b1', 'build', 'done', null, 'sonnet'), card('v1', 'verify-code', 'done', 'reject', 'opus')] },
        { index: 2, started_ms: 1, ended_ms: 2, duration_seconds: 300, verdicts: { 'verify-code': 'pass', 'verify-behavior': 'pass' }, cards: [card('b2', 'build', 'done', null, 'sonnet'), card('v2', 'verify-code', 'done', 'pass', 'opus'), card('v3', 'verify-behavior', 'done', 'pass', 'gpt')] },
      ],
      stage_flow: [stage('build', 'Build', 'pass', 0, 90_000), stage('mechanical_verification', 'Mechanical Verification', 'pass', 90_000, 158_000), stage('ai_verification', 'AI Verification', 'pass', 158_000, 200_000), stage('merge_gate', 'Merge Gate', 'running', 200_000)] },
    { ...unit('pr:2', 'running', 'Busy one'), ...DETAIL_UNIT, badge: 'Running', change: null, checks: [check('harness', 'h1', 'pass')], merge_gate: null,
      active_seconds: 3600, anchor_epoch_ms: anchorMs, live_anchors_ms: [anchorMs],
      rounds: [{ index: 1, started_ms: 0, ended_ms: null, duration_seconds: null, verdicts: { 'verify-behavior': 'pass' }, cards: [
        card('b9', 'build', 'done', null, 'sonnet'), card('c9', 'verify-code', 'running', null, 'gpt-6', { anchor_epoch_ms: anchorMs }), card('d9', 'verify-behavior', 'done', 'pass', 'opus')] }],
      stage_flow: [stage('build', 'Build', 'pass', 0, 60_000), stage('mechanical_verification', 'Mechanical Verification', 'pass', 60_000, 70_000), stage('ai_verification', 'AI Verification', 'running', 70_000), stage('merge_gate', 'Merge Gate', 'pending')] },
  ],
  ...o,
})

interface Answers { [key: string]: unknown }

/** Answer `['factonio','v2',...rest]` queries by `rest.join('/')`; anything unlisted stays loading. */
function serve(answers: Answers) {
  env.queryData = { v2: (o: Opts) => {
    const k = (o.queryKey as QueryKey).slice(2).join('/')
    return Object.hasOwn(answers, k) ? ok(answers[k]) : LOADING
  } }
}
const sessionAnswers = (o: Answers = {}): Answers => ({
  status: status(ATT(5)), 'meta/taxonomy': TAXONOMY, [`workstreams/session/${S}`]: WORKSTREAMS, [`inbox/session/${S}`]: SESSION_INBOX,
  'workstream/alpha': DETAIL(Date.now() - 30_000), ...o,
})

afterEach(() => {
  env.queryData = {}
  env.navigations.length = 0
  Reflect.deleteProperty(globalThis, 'ResizeObserver')
})

function withWidth(width: number) {
  ;(globalThis as Rec)['ResizeObserver'] = class {
    constructor(private readonly cb: (e: unknown[]) => void) {}
    observe() { this.cb([{ contentRect: { width } }]) }
    disconnect() { /* nothing to release */ }
  }
}

function mountRail(opts: { focused?: string | null; width?: number; answers?: Answers; storage?: Storage; rest?: (p: string, o?: unknown) => unknown; ctx?: Rec } = {}): Mounted {
  if (opts.width !== undefined) withWidth(opts.width)
  serve(opts.answers ?? sessionAnswers())
  return mountArea('pane', { focused: opts.focused === undefined ? S : opts.focused, storage: opts.storage ?? makeStorage(), ...(opts.rest ? { rest: opts.rest } : {}), ...(opts.ctx ? { ctx: opts.ctx } : {}) })
}

const sections = (tree: unknown) => findAll(tree, n => n.type === 'section' && typeof n.props['data-ws'] === 'string').map(h => h.node)
const wsIds = (tree: unknown) => sections(tree).map(n => n.props['data-ws'])
const section = (tree: unknown, id: string) => get(tree, n => n.type === 'section' && n.props['data-ws'] === id, `workstream ${id}`)
const rows = (n: unknown) => findAll(n, byAttr('data-action', 'toggle-unit')).map(h => h.node.props['data-unit'])
const link = (tree: unknown, text: string) => get(tree, n => n.type === 'a' && normText(n).startsWith(text), `link ${text}`)
const hit = (tree: unknown, pred: (n: HostNode) => boolean) => must(find(tree, pred), 'target')
const segBtn = (tree: unknown, v: string) => hit(tree, n => n.props['className'] === 'fc2-seg-btn' && n.props['data-value'] === v)
const toggleUnit = (m: Mounted, key: string) => fire(find(section(m.render(), 'alpha'), n => n.props['data-action'] === 'toggle-unit' && n.props['data-unit'] === key))

describe('session watch rail', () => {
  test('header: Factonio, Open page ↗ and This chat · All chats with served counts, never the session id; Active · All persists', async () => {
    const m = mountRail()
    let tree = m.render()
    // The header never names the focused session id; its only way out carries ↗.
    expect(normText(get(tree, hasCls('fc2-rail-title')))).toBe('Factonio Open page ↗')
    expect(normText(get(tree, hasCls('fc2-rail-head')))).not.toContain(S)
    expect(link(tree, 'Open page').props['href']).toBe('/factonio')
    // This chat = the session's served need-you count, All chats = /status attention (no client arithmetic).
    expect(['session', 'global'].map(v => [normText(segBtn(tree, v).node), segBtn(tree, v).node.props['aria-label'], segBtn(tree, v).node.props['aria-pressed']]))
      .toEqual([['This chat 2', 'This chat, 2 need you', 'true'], ['All chats 5', 'All chats, 5 need you', 'false']])
    expect(findAll(get(tree, hasCls('fc2-rail-scope')), byAttr('data-glyph', 'dia')).length).toBe(2)
    expect(['active', 'all'].map(v => normText(segBtn(tree, v).node))).toEqual(['Active 2', 'All 3'])
    expect(wsIds(tree)).toEqual(['alpha', 'beta'])
    fire(segBtn(tree, 'all'))
    tree = m.render()
    expect([wsIds(tree), segBtn(tree, 'all').node.props['aria-pressed']]).toEqual([['alpha', 'beta', 'gamma'], 'true'])
    // The request paths: only the documented session parameters.
    for (const q of env.queries.filter(r => ['workstreams', 'inbox'].includes(String(r.key[2])))) await q.fn?.({} as never)
    await tick()
    expect(m.rests.map(r => r.path)).toEqual(expect.arrayContaining([`/v2/workstreams?scope=session&session_id=${S}`, `/v2/inbox?scope=session&session_id=${S}`]))
  })

  test('pinned Needs you at 320px: each item is its title and served actions inline; nothing navigates', () => {
    const m = mountRail({ width: 320 })
    const tree = m.render()
    const needs = get(tree, hasCls('fc2-needs'))
    const items = findAll(needs, n => n.type === 'li' && n.props['data-variant'] === 'rail').map(h => h.node)
    // V1: collapsed, the head is the title alone; the repository shows nowhere in the item until it opens.
    expect(items.map(n => normText(get(n, byAttr('data-action', 'toggle-item'))))).toEqual(['Item land:1', 'Item design:a'])
    expect(items.map(n => normText(n).includes('acme'))).toEqual([false, false])
    // Expanded, the body carries sentence, context, kind · repository · age and the way out; the repository once.
    fire(find(stackItem(m.render(), 'land:1'), byAttr('data-action', 'toggle-item')))
    const open = stackItem(m.render(), 'land:1')
    expect([normText(get(open, byAttr('data-action', 'toggle-item'))), normText(open).split('acme').length - 1]).toEqual(['Item land:1', 1])
    expect(normText(get(open, hasCls('fc2-item-body')))).toContain('ctx land:1')
    expect(normText(get(open, hasCls('fc2-item-body')))).toContain('Open in Work')
    expect(normText(get(open, byAttr('data-chip', 'repo')))).toBe('acme')
    expect(get(items[0], byAttr('data-action', 'hold')).props['aria-label']).toBe('Land #41: Item land:1')
    // V2: the typed SHA hides behind "Type SHA instead": one button high, no text field yet.
    expect([normText(get(items[0], byAttr('data-action', 'type-sha'))), findAll(needs, n => n.type === 'input' || n.type === 'textarea').length]).toEqual(['Type SHA instead', 0])
    expect(find(needs, n => n.type === 'a')).toBeNull()
    expect(env.navigations).toEqual([])
    // Session 2 of 5: the served outside count (3) switches scope in place; it is a button, never a link.
    const other = get(needs, byAttr('data-action', 'other-chats'))
    expect([other.type, normText(other)]).toEqual(['button', '3 more in other chats'])
    serve(sessionAnswers({ [`inbox/session/${S}`]: { ...SESSION_INBOX, summary: { ...SESSION_INBOX.summary, outside_need_you_count: 0 } } }))
    expect(find(m.render(), byAttr('data-action', 'other-chats'))).toBeNull()
  })

  test('unit disclosure rows: chevron, title, right slot and ↗, then line 2 (spine, phase line, #N); the stock spinner while running', () => {
    const now = spyOn(performance, 'now').mockReturnValue(3_700)
    const m = mountRail()
    const tree = m.render()
    const alpha = section(tree, 'alpha')
    const row = (key: string) => get(alpha, n => n.props['data-action'] === 'toggle-unit' && n.props['data-unit'] === key)
    expect(get(row('pr:1'), byAttr('role', 'img')).props['aria-label']).toBe('Build passed, Mechanical Verification passed, AI Verification waiting, Merge Gate waiting')
    // Needs you: the warn verb leads line 2; the change number closes it.
    expect([normText(row('pr:1')), row('pr:1').props['aria-expanded'], find(row('pr:1'), hasCls('fc2-chev')) !== null]).toEqual(['Land me Ready to land #41', 'false', true])
    // Running: spinner + live active time (served active + open lanes), then the stage it is at and its served tally.
    expect(normText(row('pr:2'))).toBe('Busy one 1h 0m AI Verification · Code Check 0/1 · Behavior Check 1/1')
    // Queued and merged rows are one line: the served badge, no spine.
    const beta = get(section(tree, 'beta'), n => n.props['data-unit'] === 'pr:9' && n.props['data-action'] === 'toggle-unit')
    expect([normText(beta), find(beta, hasCls('fc2-spine'))]).toEqual(['Unit pr:9 Queued', null])
    // Only the ↗ changes the canvas: Inspector on that unit and its served featured stage.
    const open = get(alpha, n => n.type === 'a' && n.props['className'] === 'fc2-u-open')
    expect([open.props['href'], open.props['aria-label'], normText(open), open.props['aria-current']]).toEqual(['/factonio?tab=workstreams&ws=alpha&unit=pr%3A1&stage=merge_gate', 'Open Land me in the Inspector', '↗', undefined])
    // Every spinner (the spine's running step and the right slot) is an image named "Running"; the spine keeps its aggregate name.
    expect(findAll(tree, byAttr('data-glyph', 'spinner')).map(h => [h.node.props['role'], h.node.props['aria-label'], h.node.props['aria-hidden']])).toEqual(Array(2).fill(['img', 'Running', undefined]))
    expect(get(row('pr:2'), hasCls('fc2-spine')).props['aria-label']).toContain('running')
    const spin = findAll(row('pr:2'), byAttr('aria-label', 'Running'))[0]!.node
    expect([spin.props['className'], spin.props['viewBox'], spin.props['role'], spin.props['style']]).toEqual(['fc2-g fc2-spin', '0 0 10 10', 'img', { animationDelay: '-100ms' }])
    expect(findAll(spin, n => n.type === 'circle' || n.type === 'path').map(h => h.node.props)).toEqual([
      { cx: 5, cy: 5, fill: 'none', r: 4, stroke: 'currentColor', strokeOpacity: 0.25, strokeWidth: 1.6, children: null },
      { d: 'M5 1a4 4 0 0 1 4 4', fill: 'none', stroke: 'currentColor', strokeLinecap: 'round', strokeWidth: 1.6, children: null },
    ])
    // Phase-locked at mount: a later render keeps the same negative delay, so the rotation never restarts.
    now.mockReturnValue(5_000)
    expect(findAll(section(m.render(), 'alpha'), byAttr('data-glyph', 'spinner')).map(h => h.node.props['style'])).toEqual([{ animationDelay: '-100ms' }, { animationDelay: '-100ms' }])
    now.mockRestore()
    expect(normText(get(alpha, hasCls('fc2-frame')))).toBe('Define · done Design · done 2 units')
    expect(liveSeconds({ active_seconds: 10, live_anchors_ms: [1_000, 3_000] }, 5_000)).toBe(16)
    // ↗ is marked current while the Inspector shows that unit.
    setLocation('#/factonio?tab=workstreams&ws=alpha&unit=pr%3A1')
    expect(get(section(m.render(), 'alpha'), n => n.props['className'] === 'fc2-u-open').props['aria-current']).toBe('page')
  })

  test('styles: the spinner turns 1.2s and stops for reduced motion or paused renderers; idle states carry the watermark', () => {
    const rule = (sel: string) => must(STYLES.split('\n').find(l => l.startsWith(`${sel} {`)), sel)
    expect(rule('.fc2-spin')).toContain('transform-origin: 50% 50%; animation: fc2-spin 1.2s linear infinite;')
    expect(rule(':root[data-renderer-animations-paused] .fc2-spin')).toContain('animation: none !important;')
    expect(STYLES).toMatch(/@media \(prefers-reduced-motion: reduce\) \{[^@]*\n {2}\.fc2-spin \{ animation: none; \}/)
    expect(STYLES).not.toMatch(/fc2-rs\b/)
    // No rail-level side pane any more: from 560px only an open unit goes two columns.
    expect(STYLES).not.toMatch(/fc2-rd\b|fc2-rd-|fc2-rail-body/)
    expect(rule('.fc2-u-body[data-layout="side"]')).toContain('grid-template-columns: minmax(0, 300px) minmax(0, 1fr);')
    expect(STYLES).toContain('--fc2-fg-2: color-mix(in srgb, var(--ui-text-primary) 70%, transparent);')
    expect(STYLES).toContain('--fc2-ok: var(--ui-success, var(--ui-green, var(--ui-text-secondary)));')
    // The mask is the generated inline PNG: no request, and it is painted in a theme colour, never a literal.
    expect(WATERMARK_MASK).toMatch(/^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/)
    expect([...STYLES.matchAll(/url\(([^)]*)\)/g)].map(m => m[1])).toEqual([`"${WATERMARK_MASK}"`])
    expect(STYLES).not.toMatch(/#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\(/i)
    const idle = ':is(.fc2-calm[data-empty="inbox"], .fc2-calm[data-empty="workstreams"], .fc2-rail-empty, .fc2-rail-list > .fc2-rail-calm:last-child):not(.fc2-rail-empty *)'
    const after = STYLES.slice(STYLES.indexOf(`\n${idle}::after {`))
    expect(after.slice(0, after.indexOf('}'))).toContain('background: color-mix(in srgb, var(--foreground, var(--ui-text-primary)) 10%, transparent);')
    expect(after).toContain('mask-image: var(--fc2-wm);')
    expect(STYLES).toContain(`@media (forced-colors: active) {\n  ${idle}::after { display: none; }\n}`)
  })

  test('more than two merged units fold behind "N merged units"; two never fold', () => {
    const m = mountRail()
    let tree = m.render()
    fire(segBtn(tree, 'all'))
    tree = m.render()
    const fold = get(section(tree, 'beta'), byAttr('data-action', 'fold-merged'))
    expect([normText(fold), fold.props['aria-expanded'], rows(section(tree, 'beta'))]).toEqual(['3 merged units', 'false', ['pr:9']])
    fire(find(section(tree, 'beta'), byAttr('data-action', 'fold-merged')))
    tree = m.render()
    expect(rows(section(tree, 'beta'))).toEqual(['m1', 'm2', 'm3', 'pr:9'])
    // gamma is done (collapsed by default): open it; its two merged units stay listed.
    fire(find(section(tree, 'gamma'), byAttr('data-action', 'toggle-ws')))
    tree = m.render()
    expect([find(section(tree, 'gamma'), byAttr('data-action', 'fold-merged')), rows(section(tree, 'gamma'))]).toEqual([null, ['m4', 'm5']])
  })

  test('the overflow menu opens the workstream or archives it after an inline confirmation', async () => {
    const m = mountRail({ rest: () => ({ ok: true, archived: true }) })
    const menu = (t: unknown) => get(section(t, 'alpha'), byAttr('data-action', 'ws-menu'))
    let tree = m.render()
    fire(find(section(tree, 'alpha'), byAttr('data-action', 'ws-menu')))
    tree = m.render()
    expect([menu(tree).props['aria-expanded'], findAll(section(tree, 'alpha'), byAttr('role', 'menuitem')).map(h => normText(h.node))]).toEqual(['true', ['Open in page ↗', 'Archive']])
    fire(find(section(tree, 'alpha'), byAttr('data-action', 'ws-open')))
    expect(env.navigations).toEqual(['/factonio?tab=workstreams&ws=alpha'])
    fire(find(section(m.render(), 'alpha'), byAttr('data-action', 'ws-menu')))
    fire(find(section(m.render(), 'alpha'), byAttr('data-action', 'ws-archive')))
    tree = m.render()
    expect(m.posts()).toEqual([])
    fire(find(section(tree, 'alpha'), byAttr('data-action', 'confirm-archive')))
    await tick()
    expect(m.posts()).toEqual([{ path: '/workstreams/alpha/archive', opts: { method: 'POST', body: { confirmed: true } } }])
    expect([m.client.invalidated, env.notifications.at(-1)]).toEqual([['factonio/v2'], { kind: 'success', message: 'Workstream archived' }])
    // Escape closes an open menu and hands focus back to its button.
    fire(find(section(m.render(), 'alpha'), byAttr('data-action', 'ws-menu')))
    keydown(get(section(m.render(), 'alpha'), hasCls('fc2-rws-menu-wrap')), 'Escape')
    expect([menu(m.render()).props['aria-expanded'], m.focusLog.at(-1)]).toEqual(['false', 'Actions for WS alpha'])
  })

  test('a refused archive shows the server message inline and posts nothing else; a 404/409 refetches /v2', async () => {
    const refuse = (status: number, detail: unknown) => {
      const m = mountRail({ rest: () => Promise.reject({ status, body: { detail } }) })
      fire(find(section(m.render(), 'alpha'), byAttr('data-action', 'ws-menu')))
      fire(find(section(m.render(), 'alpha'), byAttr('data-action', 'ws-archive')))
      fire(find(section(m.render(), 'alpha'), byAttr('data-action', 'confirm-archive')))
      return m
    }
    for (const [status, detail, msg, refetch] of [
      [409, { code: 'conflict', message: 'A card is running.' }, 'A card is running.', true],
      [409, { ok: false, refused: true, error: 'The workstream has running cards.' }, 'The workstream has running cards.', true],
      [404, 'Unknown workstream.', 'Unknown workstream.', true],
      [503, { code: 'unavailable', message: 'trail.db is unreadable.' }, 'trail.db is unreadable.', false],
    ] as const) {
      env.notifications.length = 0
      const m = refuse(status, detail)
      await tick()
      expect([status, normText(get(section(m.render(), 'alpha'), byAttr('role', 'alert')))]).toEqual([status, msg])
      expect([status, m.posts().length, m.client.invalidated, env.notifications]).toEqual([status, 1, refetch ? ['factonio/v2'] : [], refetch ? [{ kind: 'error', message: msg }] : []])
    }
  })

  test('an in-flight archive stays single-flight across Cancel and reopening the menu', async () => {
    let settle: (v: unknown) => void = () => undefined
    const m = mountRail({ rest: () => new Promise(r => { settle = r }) })
    const at = (action: string) => find(section(m.render(), 'alpha'), byAttr('data-action', action))
    fire(at('ws-menu'))
    fire(at('ws-archive'))
    fire(at('confirm-archive'))
    fire(at('cancel-archive'))
    fire(at('ws-menu'))
    const item = must(at('ws-archive'), 'archive item').node
    expect([normText(item), item.props['disabled']]).toEqual(['Archiving…', true])
    fire(at('ws-archive'))
    const again = at('confirm-archive')
    if (again !== null) fire(again)
    await tick()
    expect(m.posts().length).toBe(1)
    settle({ ok: true, archived: true })
    await tick()
    fire(at('ws-menu'))
    const done = must(at('ws-archive'), 'archive item').node
    expect([normText(done), done.props['disabled'], m.posts().length]).toEqual(['Archive', false, 1])
  })

  test('an in-flight archive stays single-flight when a refresh unmounts its row and All remounts it', async () => {
    let settle: (v: unknown) => void = () => undefined
    const answers = sessionAnswers()
    const m = mountRail({ answers, rest: () => new Promise(r => { settle = r }) })
    const at = (action: string) => find(section(m.render(), 'alpha'), byAttr('data-action', action))
    fire(at('ws-menu'))
    fire(at('ws-archive'))
    fire(at('confirm-archive'))
    // A background refresh moves alpha to waiting: the Active filter drops its row, unmounting its menu.
    answers[`workstreams/session/${S}`] = { ...WORKSTREAMS, workstreams: WORKSTREAMS.workstreams.map(w => (w.workstream === 'alpha' ? { ...w, status: 'waiting' } : w)) }
    expect(wsIds(m.render())).toEqual(['beta'])
    fire(segBtn(m.render(), 'all'))
    fire(at('ws-menu'))
    const item = must(at('ws-archive'), 'archive item').node
    expect([normText(item), item.props['disabled']]).toEqual(['Archiving…', true])
    fire(at('ws-archive'))
    const again = at('confirm-archive')
    if (again !== null) fire(again)
    await tick()
    expect(m.posts().length).toBe(1)
    settle({ ok: true, archived: true })
    await tick()
    fire(at('ws-menu'))
    const done = must(at('ws-archive'), 'archive item').node
    expect([normText(done), done.props['disabled'], m.posts().length]).toEqual(['Archive', false, 1])
  })

  const toggle = (m: Mounted, key: string) => fire(find(section(m.render(), 'alpha'), n => n.props['data-action'] === 'toggle-unit' && n.props['data-unit'] === key))
  const expanded = (tree: unknown) => findAll(tree, byAttr('data-action', 'toggle-unit')).filter(h => h.node.props['aria-expanded'] === 'true').map(h => h.node.props['data-unit'])
  const stageRow = (tree: unknown, code: string) => get(tree, n => n.props['data-action'] === 'stage' && n.props['data-stage'] === code, `stage ${code}`)
  const detailQueries = () => env.queries.filter(q => (q.key as unknown[]).join('/') === 'factonio/v2/workstream/alpha').length

  test('a unit row opens its Signal Spine in place and never navigates, at 320px and 600px; the open set survives a remount', () => {
    for (const width of [320, 600]) {
      env.navigations.length = 0
      const storage = makeStorage()
      const m = mountRail({ width, storage })
      m.render()
      toggle(m, 'pr:1')
      toggle(m, 'pr:2')
      const tree = m.render()
      expect([width, env.navigations, expanded(tree)]).toEqual([width, [], ['pr:1', 'pr:2']])
      expect(storage.data['rail.open']).toEqual(['alpha\u0000pr:1', 'alpha\u0000pr:2'])
      // One workstream detail query for the open section, however many of its rows are open.
      expect(detailQueries()).toBe(1)
      const body = get(tree, byAttr('id', 'fc2-ub-alpha-pr_3a_1'))
      expect([body.props['data-layout'], get(section(tree, 'alpha'), n => n.props['aria-controls'] === 'fc2-ub-alpha-pr_3a_1').props['data-unit']]).toEqual([width >= 560 ? 'side' : undefined, 'pr:1'])
      // Four stage rows, each named by its served label and state for screen readers; no stage detail yet.
      const stages = findAll(body, byAttr('data-action', 'stage')).map(h => h.node)
      expect(stages.map(n => get(n, byAttr('role', 'img')).props['aria-label'])).toEqual(['Build passed', 'Mechanical Verification passed', 'AI Verification passed', 'Merge Gate running'])
      expect(stages.map(normText)).toEqual(['Build 2 rounds 1m 30s sonnet', 'Mechanical Verification 1m 8s Harness 2/2', 'AI Verification 42s Code Check Pass Behavior Check Pass', 'Merge Gate CI 1/3 Reviews Approved Branch Up to date'])
      expect([stages.map(n => n.props['aria-expanded']), find(body, hasCls('fc2-sp-peek'))]).toEqual([['false', 'false', 'false', 'false'], null])
      // A running or failing stage shows its live strip without a click: the CI checks that are not green.
      expect(findAll(get(body, hasCls('fc2-sp-live')), hasCls('fc2-ck')).map(h => normText(h.node))).toEqual(['e2e', 'unit 1m 15s Open the run'])
      // Remount with the same storage: still open. A second click closes, still without navigating.
      const again = mountRail({ width, storage })
      again.render()
      expect(expanded(again.render())).toEqual(['pr:1', 'pr:2'])
      toggle(again, 'pr:1')
      expect([expanded(again.render()), storage.data['rail.open'], env.navigations]).toEqual([['pr:2'], ['alpha\u0000pr:2'], []])
    }
    // The stored set keeps only non-blank ids, the 24 most recent.
    const stored = makeStorage({ 'rail.open': [...Array.from({ length: 30 }, (_, i) => `w\u0000u${i}`), '', 7, 'alpha\u0000pr:2'] })
    const m = mountRail({ storage: stored })
    expect(expanded(m.render())).toEqual(['pr:2'])
    toggle(m, 'pr:1')
    expect((stored.data['rail.open'] as string[]).length).toBe(24)
    expect((stored.data['rail.open'] as string[]).slice(-2)).toEqual(['alpha\u0000pr:2', 'alpha\u0000pr:1'])
    expect(mountRail({ storage: makeStorage({ 'rail.open': 'alpha\u0000pr:1' }) }).render()).toBeTruthy()
  })

  test('a stage row opens one flat detail with the stage\'s served facts; Escape closes it; from 560px it sits beside the spine', () => {
    for (const width of [320, 600]) {
      const m = mountRail({ width })
      m.render()
      toggle(m, 'pr:1')
      fire(find(m.render(), n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'merge_gate'))
      let tree = m.render()
      const peek = get(tree, hasCls('fc2-sp-peek'))
      expect([stageRow(tree, 'merge_gate').props['aria-expanded'], stageRow(tree, 'merge_gate').props['aria-controls'], peek.props['id']]).toEqual(['true', 'fc2-ub-alpha-pr_3a_1-merge_gate', 'fc2-ub-alpha-pr_3a_1-merge_gate'])
      expect(normText(peek)).toBe(`${width >= 560 ? 'Merge Gate ' : ''}1 of 3 CI checks passed. squash Head abcdef123456 Checked — Open Merge Gate in Inspector ↗`)
      expect(get(peek, n => n.type === 'a').props['href']).toBe('/factonio?tab=workstreams&ws=alpha&unit=pr%3A1&stage=merge_gate')
      // Same state, new place: under its stage row when narrow, in the right column when wide.
      const side = find(tree, hasCls('fc2-u-side'))
      const inSide = side === null ? null : find(side.node, hasCls('fc2-sp-peek'))
      expect([width, inSide !== null, find(stageRow(tree, 'merge_gate'), hasCls('fc2-sp-peek'))]).toEqual([width, width >= 560, null])
      // Another stage replaces it (one per unit); the row's ↗ and the footer follow the open stage.
      fire(find(tree, n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'build'))
      tree = m.render()
      expect(findAll(tree, hasCls('fc2-sp-peek')).map(h => h.node.props['data-stage'])).toEqual(['build'])
      expect(normText(get(tree, hasCls('fc2-sp-peek')))).toContain('sonnet 30s Round 1 Code Check: Reject 6m 54s Open Build in Inspector ↗')
      expect(get(section(tree, 'alpha'), n => n.props['className'] === 'fc2-u-open').props['href']).toBe('/factonio?tab=workstreams&ws=alpha&unit=pr%3A1&stage=build')
      expect(get(get(tree, hasCls('fc2-u-foot')), n => n.type === 'a').props['href']).toBe('/factonio?tab=workstreams&ws=alpha&unit=pr%3A1&stage=build')
      // Escape closes it and hands focus back to its stage row.
      expect(keydown(get(tree, hasCls('fc2-sp-peek')), 'Escape').prevented).toBe(true)
      tree = m.render()
      expect([find(tree, hasCls('fc2-sp-peek')), m.focusLog.at(-1)?.startsWith('Build'), env.navigations]).toEqual([null, true, []])
      expect(keydown(get(tree, hasCls('fc2-u-body')), 'Enter').prevented).toBe(false)
    }
  })

  test('need strip: a hold-or-SHA action runs in the rail; a form opens its Inbox row; a being-handled item is one calm line; footer', () => {
    const rejected = item('rej:2', 'review_rejection', true, { unit_key: 'pr:2', actions: [{ ...LAND, kind: 'countersign', label: 'Countersign', confirmation: 'confirm', inputs: [{ name: 'reason', label: 'Reason', type: 'multiline', required: true, max_length: 500 }] }] })
    const m = mountRail({ answers: sessionAnswers({ [`inbox/session/${S}`]: { ...SESSION_INBOX, items: [...SESSION_INBOX.items, rejected] } }) })
    m.render()
    toggle(m, 'pr:1')
    toggle(m, 'pr:2')
    let tree = m.render()
    const need = (key: string) => get(get(tree, byAttr('id', `fc2-ub-alpha-${key.replace(':', '_3a_')}`)), hasCls('fc2-u-need'))
    const land = need('pr:1')
    expect([land.props['data-needs'], get(land, byAttr('data-confirmation', 'hold_or_sha')).props['data-kind'], normText(get(land, byAttr('data-action', 'hold')))]).toEqual(['true', 'land_change', 'Land #41'])
    expect(find(land, n => n.type === 'a')).toBeNull()
    // The rail is input-free: a hold-or-SHA action is the hold alone, never the SHA text field (that stays on the page).
    expect([findAll(tree, n => n.type === 'input' || n.type === 'textarea').length, normText(get(land, hasCls('fc2-help')))]).toEqual([0, 'Squash-merges #41. Press and hold for 1 second.'])
    const form = need('pr:2')
    expect([find(form, byAttr('data-kind', 'countersign')), normText(form)]).toEqual([null, 's Review rejection in Inbox ↗'])
    expect(get(form, n => n.type === 'a').props['href']).toBe('/factonio?tab=inbox&item=rej%3A2')
    // Footer: the change as a forge link, head, method and the way into the Inspector at the featured stage.
    const foot = get(get(tree, byAttr('id', 'fc2-ub-alpha-pr_3a_1')), hasCls('fc2-u-foot'))
    expect(normText(foot)).toBe('#41 abcdef123456 squash Open in Inspector ↗')
    expect(get(foot, n => n.type === 'a').props['href']).toBe('/factonio?tab=workstreams&ws=alpha&unit=pr%3A1&stage=merge_gate')
    fire(find(foot, byAttr('data-action', 'open-change')))
    // Being handled: the served retry sentence, nothing needed; the phase line carries its context.
    const handled = item('rej:2', 'review_rejection', false, { unit_key: 'pr:2', sentence: 'Retry 2 of 3 is running.', context: 'Retry 2 of 3 is running' })
    serve(sessionAnswers({ [`inbox/session/${S}`]: { ...SESSION_INBOX, items: [...SESSION_INBOX.items, handled] } }))
    tree = m.render()
    expect([need('pr:2').props['data-needs'], normText(need('pr:2'))]).toEqual(['false', 'Retry 2 of 3 is running. Nothing needed from you.'])
    expect(normText(get(section(tree, 'alpha'), n => n.props['data-action'] === 'toggle-unit' && n.props['data-unit'] === 'pr:2'))).toBe('Busy one 1h 0m AI Verification · Retry 2 of 3 is running')
    // The running AI stage shows its lanes grouped by served phase, live.
    const ai = get(get(tree, byAttr('id', 'fc2-ub-alpha-pr_3a_2')), n => n.props['data-stage'] === 'ai_verification' && n.type === 'li')
    expect(findAll(ai, hasCls('fc2-lanes-g')).map(h => normText(h.node))).toEqual([expect.stringMatching(/^Code Check gpt-6 1m \d+s$/), 'Behavior Check opus Pass 30s'])
  })

  test('an opened Mechanical Verification or Merge Gate detail lists the failing checks past the live strip\'s three, with their run links', async () => {
    const fails = (group: string) => [1, 2, 3, 4, 5].map(n => check(group, `${group}${n}`, 'fail', { url: `https://ci.example/${group}/${n}`, duration_seconds: n }))
    const flow = [stage('build', 'Build', 'pass', 0, 1), stage('mechanical_verification', 'Mechanical Verification', 'fail', 1, 2), stage('ai_verification', 'AI Verification', 'pass', 2, 3), stage('merge_gate', 'Merge Gate', 'fail', 3, 4)]
    const base = DETAIL(Date.now())
    const detail = { ...base, units: base.units.map(u => (u.key === 'pr:1' ? { ...u, checks: [...fails('harness'), ...fails('ci')], stage_flow: flow } : u)) }
    for (const width of [320, 600]) for (const [code, group] of [['mechanical_verification', 'harness'], ['merge_gate', 'ci']] as const) {
      const opened: string[] = []
      const m = mountRail({ width, answers: sessionAnswers({ 'workstream/alpha': detail }), ctx: { os: { openExternal: async (u: string) => { opened.push(u); return true } } } })
      m.render()
      toggle(m, 'pr:1')
      fire(find(m.render(), n => n.props['data-action'] === 'stage' && n.props['data-stage'] === code))
      const tree = m.render()
      const names = (n: unknown) => findAll(n, hasCls('fc2-ck')).map(h => h.node.props['data-name'])
      const live = get(get(tree, n => n.type === 'li' && n.props['data-stage'] === code), hasCls('fc2-sp-live'))
      expect([width, code, names(live), normText(live)]).toEqual([width, code, [1, 2, 3].map(n => `${group}${n}`), expect.stringContaining('and 2 more in the Inspector')])
      const peek = get(tree, hasCls('fc2-sp-peek'))
      expect([width, code, names(peek)]).toEqual([width, code, [`${group}4`, `${group}5`]])
      const fifth = get(peek, n => n.props['data-name'] === `${group}5`)
      expect(normText(fifth)).toBe(`${group}5 5s Open the run`)
      fire(find(fifth, byAttr('data-action', 'open-run')))
      await tick()
      expect(opened).toEqual([`https://ci.example/${group}/5`])
    }
  })

  test('rollout skew: an older backend without the newer additive fields renders every row, spine and stage detail without crashing', () => {
    const drop = (o: Rec, keys: string[]) => Object.fromEntries(Object.entries(o).filter(([k]) => !keys.includes(k)))
    const SUMMARY = ['badge', 'tone', 'change', 'featured_stage']
    const legacyList = { ...WORKSTREAMS, workstreams: WORKSTREAMS.workstreams.map(w => drop({ ...w, units: w.units.map(u => drop(u, SUMMARY)) }, ['needs', 'audit_count'])) }
    const base = DETAIL(Date.now())
    const legacyUnit = (u: Rec) => ({
      ...drop(u, [...SUMMARY, 'fast_path', 'retry']),
      checks: (u['checks'] as Rec[]).map(c => drop(c, ['duration_seconds'])),
      merge_gate: u['merge_gate'] === null ? null : { ...(u['merge_gate'] as Rec), cells: ((u['merge_gate'] as Rec)['cells'] as Rec[]).map(c => drop(c, ['value'])) },
    })
    const legacyDetail = { ...drop(base, ['framing_cards', 'audit_count']), units: base.units.map(u => legacyUnit(u as Rec)) }
    const answers = sessionAnswers({ 'meta/taxonomy': drop(TAXONOMY, ['card_phases']), [`workstreams/session/${S}`]: legacyList, 'workstream/alpha': legacyDetail })
    for (const width of [320, 600]) {
      const m = mountRail({ width, answers })
      expect(rows(section(m.render(), 'alpha'))).toEqual(['pr:1', 'pr:2'])
      toggle(m, 'pr:1')
      toggle(m, 'pr:2')
      for (const key of ['pr:1', 'pr:2']) for (const code of ['build', 'mechanical_verification', 'ai_verification', 'merge_gate']) {
        fire(find(get(m.render(), byAttr('id', `fc2-ub-alpha-${key.replace(':', '_3a_')}`)), n => n.props['data-action'] === 'stage' && n.props['data-stage'] === code))
        const text = normText(m.render())
        expect([width, key, code, /undefined|NaN|\[object/.test(text)]).toEqual([width, key, code, false])
      }
      // Absent additive fields render nothing: no change number, no retry chip, the CI tally still counts served checks.
      const tree = m.render()
      expect(normText(get(section(tree, 'alpha'), n => n.props['data-action'] === 'toggle-unit' && n.props['data-unit'] === 'pr:1'))).toBe('Land me Ready to land')
      expect(normText(stageRow(tree, 'merge_gate'))).toBe('Merge Gate CI 1/3 Reviews Branch')
    }
  })

  test('a unit-less workstream surfaces its detail loading, error and refresh failure in the framing area, keeping the summary', () => {
    const empty = { ...WORKSTREAMS, workstreams: [ws('alpha', 'in_progress', [])] }
    const failed = new Error('503: {"detail":{"code":"store_unavailable","message":"kanban.db is unreadable."}}')
    const cases: [QueryResult, string][] = [
      [LOADING, 'loading'], [{ data: undefined, isLoading: false, isError: true, error: failed }, 'error'], [{ ...ok(DETAIL(Date.now(), { units: [] })), isError: true, error: failed }, 'content'],
    ]
    for (const [answer, state] of cases) {
      const answers = sessionAnswers({ [`workstreams/session/${S}`]: empty })
      env.queryData = { v2: (o: Opts) => {
        const k = (o.queryKey as QueryKey).slice(2).join('/')
        return k === 'workstream/alpha' ? answer : Object.hasOwn(answers, k) ? ok(answers[k]) : LOADING
      } }
      const alpha = section(mountArea('pane', { focused: S, storage: makeStorage() }).render(), 'alpha')
      const text = normText(alpha)
      expect([state, get(alpha, byAttr('data-state', state)) !== null, text.includes('No delivery units yet.')]).toEqual([state, true, true])
      if (state === 'error') expect(text).toContain('kanban.db is unreadable.')
      if (state === 'content') expect(text).toContain('Live updates paused · retrying')
    }
  })

  test('distinct unit keys keep distinct disclosure ids; a completed Build card is Done, not Waiting; a formal-only Mechanical Verification failure is shown', () => {
    const base = DETAIL(Date.now())
    const [land] = base.units as Rec[]
    const flow = [stage('build', 'Build', 'pass', 0, 1), stage('mechanical_verification', 'Mechanical Verification', 'fail', 1, 2), stage('ai_verification', 'AI Verification', 'pending'), stage('merge_gate', 'Merge Gate', 'pending')]
    const keys = ['local:feat/x', 'local:feat-x']
    const list = { ...WORKSTREAMS, workstreams: [ws('alpha', 'needs_you', keys.map(k => unit(k, 'gate_wait', k)))] }
    const units = keys.map(key => ({ ...land, key, title: key, checks: [check('formal', 'Formal Check', 'fail')], stage_flow: flow }))
    const m = mountRail({ width: 320, answers: sessionAnswers({ [`workstreams/session/${S}`]: list, 'workstream/alpha': { ...base, units } }) })
    m.render()
    for (const key of keys) toggle(m, key)
    let tree = m.render()
    const controls = findAll(tree, byAttr('data-action', 'toggle-unit')).map(h => h.node.props['aria-controls'] as string)
    const bodies = findAll(tree, hasCls('fc2-u-body')).map(h => h.node.props['id'])
    expect([new Set(controls).size, bodies]).toEqual([2, controls])
    const body = (key: string) => get(m.render(), byAttr('data-unit', key))
    fire(find(body(keys[0] ?? ''), n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'build'))
    fire(find(body(keys[1] ?? ''), n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'build'))
    tree = m.render()
    const peeks = findAll(tree, hasCls('fc2-sp-peek')).map(h => h.node.props['id'])
    expect([new Set(peeks).size, peeks.every((id, i) => id === `${controls[i] ?? ''}-build`)]).toEqual([2, true])
    // b2 is a finished Build card with no verdict: announced as done.
    const lane = get(get(tree, byAttr('data-id', 'b2')), byAttr('role', 'img'))
    expect(lane.props['aria-label']).toBe('Done')
    // No harness rows but a failed Formal outcome (a failed pin checkout): shown, never "Not started".
    fire(find(body(keys[0] ?? ''), n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'mechanical_verification'))
    const opened = body(keys[0] ?? '')
    expect(normText(get(opened, hasCls('fc2-sp-peek')))).not.toContain('Not started')
    expect(findAll(opened, hasCls('fc2-ck')).map(h => h.node.props['data-name'])).toEqual(['Formal Check'])
    expect(normText(get(opened, n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'mechanical_verification'))).toContain('Formal Check failed')
  })

  test('a detail payload without units renders its rows and an open unit calmly instead of throwing', () => {
    const m = mountRail({ answers: sessionAnswers({ 'workstream/alpha': DETAIL(Date.now(), { units: null }) }) })
    expect(rows(section(m.render(), 'alpha'))).toEqual(['pr:1', 'pr:2'])
    toggle(m, 'pr:1')
    expect(normText(section(m.render(), 'alpha'))).toContain('That unit is not in this workstream.')
  })

  test('a running Define shows a live framing row (spinner, timer, vendor chip) and counts Arena candidates; an awaiting design links its Inbox item', () => {
    const anchor = Date.now() - 65_000
    const framing = ws('alpha', 'in_progress', [], { framing: { define: 'running', design: null }, planned_units: null })
    const list = { ...WORKSTREAMS, workstreams: [framing] }
    const define = card('def1', 'define', 'running', null, 'opus', { title: 'Define the export', anchor_epoch_ms: anchor, active_seconds: 10 })
    const detail = DETAIL(anchor, { units: [], framing_cards: [card('old', 'define', 'done', null, 'opus'), define], arenas: [{ arena_id: 'ar1', title: 'Layouts', status: 'running', target: 'design', created_ms: 1, candidate_count: 3 }] })
    let tree = mountRail({ answers: sessionAnswers({ [`workstreams/session/${S}`]: list, 'workstream/alpha': detail }) }).render()
    const alpha = section(tree, 'alpha')
    const live = get(alpha, byAttr('aria-label', 'Framing in progress'))
    expect(findAll(live, n => n.type === 'li').map(h => normText(h.node))).toEqual(['Define · Define the export acme · opus 1m 15s'])
    expect(get(live, byAttr('data-glyph', 'spinner')).props['aria-label']).toBe('Running')
    expect(normText(get(alpha, byAttr('data-arena', 'ar1')))).toBe('Arena Layouts 3 candidates')
    expect(normText(alpha)).not.toContain('No delivery units yet.')
    // Nothing running: the empty copy is back. A design awaiting approval: its verb and the Inbox item.
    const awaiting = ws('alpha', 'needs_you', [], { framing: { define: 'done', design: 'awaiting' } })
    tree = mountRail({ answers: sessionAnswers({ [`workstreams/session/${S}`]: { ...list, workstreams: [awaiting] }, 'workstream/alpha': DETAIL(anchor, { units: [] }) }) }).render()
    const need = get(section(tree, 'alpha'), hasCls('fc2-rws-need'))
    expect([normText(need), get(need, n => n.type === 'a').props['href']]).toEqual(['Approve design Approve design in Inbox ↗', '/factonio?tab=inbox&item=design%3Aa'])
    expect(normText(section(tree, 'alpha'))).toContain('Units appear when the design is approved.')
    tree = mountRail({ answers: sessionAnswers({ [`workstreams/session/${S}`]: { ...list, workstreams: [{ ...framing, framing: { define: 'done', design: null } }] }, 'workstream/alpha': DETAIL(anchor, { units: [] }) }) }).render()
    expect(normText(section(tree, 'alpha'))).toContain('No delivery units yet.')
  })

  test('an older backend gets the per-surface notice instead of the rail', () => {
    const tree = mountRail({ answers: { status: status(ATT(0), ['v2_inbox']) } }).render()
    expect(get(tree, byAttr('data-state', 'unsupported')).props['data-missing']).toBe('v2_workstreams')
    expect(normText(tree)).toContain('The Factonio rail needs a newer Factonio backend.')
  })
})

// --- sidebar cockpit: scope, Needs you actions, Being handled, reveal --------------------------------------------

const WHY = [{ name: 'reason', label: 'Why', type: 'multiline', required: true, max_length: 500 }]
const APPROVE = { ...LAND, kind: 'approve_design', label: 'Approve design', consequence_label: 'Units are planned from this design.', endpoint: '/designs/approve', pins: { workstream: 'alpha' }, inputs: WHY, confirmation: 'confirm', accepts_idempotency_key: false }
const REVISE = { ...APPROVE, kind: 'reject_design', label: 'Request revision', consequence_label: 'Design runs again with your note.', endpoint: '/designs/reject' }
const PUBLISH = { ...LAND, kind: 'publish_change', label: 'Publish change', consequence_label: 'Pushes the branch.', endpoint: '/changes/publish', pins: { expected_digest: '0123abcd99' }, accepts_idempotency_key: false }
const COCKPIT_INBOX = { ...SESSION_INBOX, summary: { ...SESSION_INBOX.summary, need_you_count: 6 }, items: [
  item('land:1', 'land_change', true, { actions: [LAND] }),
  item('design:a', 'approve_design', true, { unit_key: null, title: 'Approve the export design', actions: [APPROVE, REVISE] }),
  item('reply:1', 'reply_blocked', true, { unit_key: 'pr:2', title: 'Pick a key store', context: 'Which store holds the keys?', card_id: 't_77' }),
  item('pub:1', 'publish_change', true, { unit_key: null, workstream: null, actions: [PUBLISH] }),
  item('land:5', 'land_change', true, { unit_key: 'pr:9', actions: [{ ...LAND, label: 'Land #45', pins: { expected_head_sha: 'feedbeef00' } }] }),
  item('fyi:1', 'review_rejection', false, { sentence: 'Retry 2 of 3 is running.', context: 'Retry 2 of 3 is running' }),
] }
const cockpit = (o: Answers = {}) => sessionAnswers({ [`inbox/session/${S}`]: COCKPIT_INBOX, ...o })
const stackItem = (tree: unknown, id: string) => get(get(tree, hasCls('fc2-needs')), n => n.type === 'li' && n.props['data-id'] === id, `item ${id}`)
const ids = (tree: unknown) => findAll(get(tree, hasCls('fc2-needs')), n => n.type === 'li' && n.props['data-variant'] === 'rail').map(h => h.node.props['data-id'])
const act = (n: HostNode, handler: string, ev: unknown = {}) => (n.props[handler] as (e: unknown) => unknown)(ev)
const settle = async () => { for (let i = 0; i < 5; i++) await tick() }
const GLOBAL_FOCUS = (items: Rec[]) => ({ scope: 'global', version: 'gf', summary: { need_you_count: 5, running_count: 1, audit_count: 0, preview: [], outside_need_you_count: null }, items })

describe('sidebar cockpit', () => {
  test('This chat | All chats switches in place, persists, and in All chats groups In this chat / Other chats by served in_session', async () => {
    const storage = makeStorage()
    const globalWs = { ...WORKSTREAMS, scope: 'global', workstreams: [{ ...WORKSTREAMS.workstreams[0], in_session: true }, ws('other', 'in_progress', [unit('o1', 'running')], { in_session: false })] }
    const globalBox = GLOBAL_FOCUS([item('land:1', 'land_change', true, { in_session: true, actions: [LAND] }), item('far:1', 'approve_design', true, { workstream: 'other', unit_key: null, in_session: false, title: 'Elsewhere' })])
    const answers = sessionAnswers({ [`workstreams/global/focus/${S}`]: globalWs, [`inbox/global/focus/${S}`]: globalBox })
    const m = mountRail({ storage, answers })
    fire(find(m.render(), byAttr('data-action', 'other-chats')))
    let tree = m.render()
    expect([segBtn(tree, 'global').node.props['aria-pressed'], storage.data['rail.scope'], env.navigations]).toEqual(['true', 'global', []])
    const needs = get(tree, hasCls('fc2-needs'))
    expect(findAll(needs, hasCls('fc2-rail-group')).map(h => normText(h.node))).toEqual(['In this chat', 'Other chats'])
    expect([ids(tree), find(needs, byAttr('data-action', 'other-chats'))]).toEqual([['land:1', 'far:1'], null])
    expect(findAll(tree, n => n.type === 'h4').map(h => normText(h.node))).toEqual(['In this chat', 'Other chats'])
    expect(wsIds(tree)).toEqual(['alpha', 'other'])
    for (const q of env.queries.filter(r => ['workstreams', 'inbox'].includes(String(r.key[2])))) await q.fn?.({} as never)
    await tick()
    expect(m.rests.map(r => r.path)).toEqual(expect.arrayContaining([`/v2/workstreams?scope=global&focus_session=${S}`, `/v2/inbox?scope=global&focus_session=${S}`]))
    // The choice survives a remount; This chat switches back in place.
    tree = mountRail({ storage, answers }).render()
    expect(segBtn(tree, 'global').node.props['aria-pressed']).toBe('true')
    fire(segBtn(tree, 'session'))
    expect([storage.data['rail.scope'], env.navigations]).toEqual(['session', []])
  })

  test('no focused chat: All chats pressed, This chat disabled with the hint, the plain global reads and a flat list', () => {
    const list = { ...WORKSTREAMS, scope: 'global', workstreams: [ws('other', 'needs_you', [], { in_session: null })] }
    for (const focused of [null, '   ']) {
      const tree = mountRail({ focused, answers: { status: status(ATT(1)), 'meta/taxonomy': TAXONOMY, 'workstreams/global//': list, 'inbox/global': GLOBAL_FOCUS([item('far:1', 'approve_design', true, { workstream: 'other', unit_key: null })]) } }).render()
      expect([segBtn(tree, 'session').node.props['disabled'], segBtn(tree, 'session').node.props['aria-pressed'], segBtn(tree, 'global').node.props['aria-pressed']]).toEqual([true, 'false', 'true'])
      expect([normText(segBtn(tree, 'session').node), normText(get(tree, hasCls('fc2-rail-hint')))]).toEqual(['This chat', 'No chat is focused, so every chat is shown.'])
      expect([ids(tree), find(tree, hasCls('fc2-rail-group')), wsIds(tree)]).toEqual([['far:1'], null, ['other']])
      expect(normText(tree)).not.toContain('No session focused')
    }
    const idle = mountRail({ focused: null, answers: { status: status(ATT(0)), 'workstreams/global//': { ...list, total_count: 0, workstreams: [] }, 'inbox/global': GLOBAL_FOCUS([]) } }).render()
    expect(normText(idle)).toContain('Nothing needs you in any chat. No workstreams yet')
    expect(find(idle, hasCls('fc2-rail-empty'))).not.toBeNull()
  })

  test('a backend that refuses focus_session (422) gets the flat global list; other failures are surfaced', () => {
    const refused = { data: undefined, isLoading: false, isError: true, error: { status: 422, body: { detail: { code: 'invalid_request', message: 'Unknown query parameter: focus_session' } } } }
    const flat = { ...WORKSTREAMS, scope: 'global' }
    for (const [code, expectText] of [[422, null], [503, 'kanban.db is unreadable.']] as const) {
      const answers = sessionAnswers({ 'workstreams/global//': flat, 'inbox/global': GLOBAL_FOCUS([]) })
      env.queryData = { v2: (o: Opts) => {
        const k = (o.queryKey as QueryKey).slice(2).join('/')
        if (k.includes('/focus/')) return code === 422 ? refused : { ...refused, error: { status: 503, body: { detail: { code: 'store_unavailable', message: 'kanban.db is unreadable.' } } } }
        return Object.hasOwn(answers, k) ? ok(answers[k]) : LOADING
      } }
      const tree = mountArea('pane', { focused: S, storage: makeStorage({ 'rail.scope': 'global' }) }).render()
      if (expectText === null) expect([wsIds(tree), find(tree, hasCls('fc2-rail-group'))]).toEqual([['alpha', 'beta'], null])
      else expect(normText(get(tree, byAttr('role', 'alert')))).toBe(expectText)
    }
  })

  test('more than 3 fold behind N more (in place); V1 expands the served sentence, context and Open in Work ↗', () => {
    const m = mountRail({ width: 320, answers: cockpit() })
    let tree = m.render()
    expect(ids(tree)).toEqual(['land:1', 'design:a', 'reply:1'])
    const fold = get(tree, byAttr('data-action', 'fold-needs'))
    expect([normText(fold), fold.props['aria-expanded']]).toEqual(['2 more', 'false'])
    fire(find(tree, byAttr('data-action', 'fold-needs')))
    tree = m.render()
    expect([ids(tree), normText(get(tree, byAttr('data-action', 'fold-needs')))]).toEqual([['land:1', 'design:a', 'reply:1', 'pub:1', 'land:5'], 'Show fewer'])
    // Expanding an item opens its body in place: the served sentence and context, the chips and the one ↗.
    fire(find(stackItem(tree, 'reply:1'), byAttr('data-action', 'toggle-item')))
    tree = m.render()
    const reply = stackItem(tree, 'reply:1')
    expect(get(reply, byAttr('data-action', 'toggle-item')).props['aria-expanded']).toBe('true')
    expect(normText(get(reply, hasCls('fc2-item-body')))).toMatch(/^s Which store holds the keys\? reply_blocked acme \d+d ago Open in Work ↗$/)
    expect(get(reply, n => n.type === 'a').props['href']).toBe('/factonio?tab=inbox&item=reply%3A1')
    expect(env.navigations).toEqual([])
    fire(find(reply, n => n.type === 'a'))
    expect(env.navigations).toEqual(['/factonio?tab=inbox&item=reply%3A1'])
  })

  test('V2: Type SHA instead opens the field (focused); a matching prefix lands once, a mismatch says so; digest pins say digest', async () => {
    const m = mountRail({ width: 320, answers: cockpit() })
    m.render()
    fire(find(stackItem(m.render(), 'land:1'), byAttr('data-action', 'type-sha')))
    let tree = m.render()
    const land = stackItem(tree, 'land:1')
    expect([find(land, byAttr('data-action', 'type-sha')), normText(get(land, hasCls('fc2-label')))]).toEqual([null, 'First 7 characters of the head SHA'])
    expect([m.focusLog.at(-1), get(land, byAttr('data-action', 'sha')).props['id']]).toEqual([expect.stringMatching(/-sha$/), m.focusLog.at(-1)])
    act(get(land, byAttr('data-action', 'sha')), 'onChange', { target: { value: 'abcdef0' } })
    expect(normText(get(stackItem(m.render(), 'land:1'), byAttr('role', 'alert')))).toBe('That SHA does not match')
    act(get(stackItem(m.render(), 'land:1'), byAttr('data-action', 'sha')), 'onChange', { target: { value: 'ABCDEF1' } })
    await settle()
    expect(m.posts()).toEqual([{ path: '/v2/land', opts: { method: 'POST', body: { expected_head_sha: 'abcdef1234567890', confirmed: true, idempotency_key: expect.stringMatching(/^ak_/) } } }])
    fire(find(m.render(), byAttr('data-action', 'fold-needs')))
    tree = m.render()
    expect(normText(get(stackItem(tree, 'pub:1'), byAttr('data-action', 'type-sha')))).toBe('Type digest instead')
    expect(normText(get(stackItem(tree, 'pub:1'), hasCls('fc2-help')))).toBe('Pushes the branch. Press and hold for 1 second.')
    expect(env.navigations).toEqual([])
  })

  test('inline Why form: opens in the item (field focused), refuses a blank Why, posts the note; a 409 shows the server message in place', async () => {
    let answer: () => unknown = () => ({ ok: true })
    const m = mountRail({ width: 320, answers: cockpit(), rest: () => answer() })
    m.render()
    const design = () => stackItem(m.render(), 'design:a')
    expect(findAll(design(), byAttr('data-action', 'open-confirm')).map(h => [normText(h.node), h.node.props['aria-label']]))
      .toEqual([['Approve design', 'Approve design: Approve the export design'], ['Request revision', 'Request revision: Approve the export design']])
    fire(find(design(), byAttr('data-action', 'open-confirm')))
    const form = get(design(), byAttr('role', 'group'))
    expect([form.props['data-density'], normText(form)]).toEqual(['compact', 'Units are planned from this design. Why (required) Confirm Cancel'])
    m.render()
    expect(m.focusLog.at(-1)).toMatch(/^fc2-act-.*approve.*-in-reason$/)
    fire(find(design(), byAttr('data-action', 'confirm')))
    await settle()
    expect([m.posts(), normText(get(design(), byAttr('role', 'alert')))]).toEqual([[], 'Why is required.'])
    // The refusal hands focus back to the field.
    expect(m.focusLog.filter(n => n.endsWith('-in-reason')).length).toBe(2)
    act(get(design(), byAttr('name', 'reason')), 'onChange', { target: { value: 'Ship it' } })
    answer = () => Promise.reject({ status: 409, body: { detail: { code: 'conflict', message: 'The design changed; review it again.' } } })
    fire(find(design(), byAttr('data-action', 'confirm')))
    await settle()
    expect(m.posts()).toEqual([{ path: '/designs/approve', opts: { method: 'POST', body: { workstream: 'alpha', reason: 'Ship it', confirmed: true } } }])
    expect([normText(get(design(), byAttr('role', 'alert'))), env.notifications.at(-1), m.client.invalidated]).toEqual(['The design changed; review it again.', { kind: 'error', message: 'The design changed; review it again.' }, ['factonio/v2']])
    expect(env.navigations).toEqual([])
  })

  test('Reply in chat prefills and focuses the composer beside the sidebar; the chat never moves', async () => {
    const drafts: unknown[] = []
    const focused: unknown[] = []
    const restore = patchHost({ composer: { insertText: (_s: unknown, text: string) => { drafts.push(text); return true }, focus: (s: unknown) => { focused.push(s) } } })
    try {
      const m = mountRail({ width: 320, answers: cockpit() })
      const btn = get(stackItem(m.render(), 'reply:1'), byAttr('data-action', 'reply-in-chat'))
      expect([normText(btn), btn.props['aria-label'], btn.props['className']]).toEqual(['Reply in chat', 'Reply in chat: Pick a key store', 'fc2-btn fc2-btn--sm'])
      fire(find(stackItem(m.render(), 'reply:1'), byAttr('data-action', 'reply-in-chat')))
      await settle()
      expect([drafts, focused, env.navigations]).toEqual([['Re: Factonio card t_77 (Pick a key store)\n> Which store holds the keys?\n\nMy answer: '], [null], []])
      expect(normText(get(stackItem(m.render(), 'reply:1'), byAttr('role', 'status')))).toBe('Reply started in the chat composer. Finish it there and send it.')
    } finally { restore() }
  })

  test('Being handled · N is a closed disclosure under the stack: served sentence per item, no action control', () => {
    const m = mountRail({ width: 320, answers: cockpit() })
    let tree = m.render()
    const disc = get(get(tree, hasCls('fc2-handled')), hasCls('fc2-disc-btn'))
    expect([normText(disc), disc.props['aria-expanded'], find(get(tree, hasCls('fc2-handled')), byAttr('data-id', 'fyi:1'))]).toEqual(['Being handled · 1', 'false', null])
    fire(find(get(tree, hasCls('fc2-handled')), hasCls('fc2-disc-btn')))
    tree = m.render()
    const row = get(get(tree, hasCls('fc2-handled')), byAttr('data-id', 'fyi:1'))
    expect([normText(row), findAll(row, n => n.type === 'button').map(h => h.node.props['data-action'])]).toEqual(['Item fyi:1 Retry 2 of 3 is running.', ['toggle-item']])
    expect(env.navigations).toEqual([])
  })

  test('reveal: revealItem stores rail.focus and reveals the pane; the rail switches scope, unfolds and focuses the item\'s first action once', async () => {
    const storage = makeStorage({ 'rail.scope': 'global' })
    const m = mountRail({ width: 320, storage, answers: cockpit() })
    m.render()
    const reveals: unknown[] = []
    const restore = patchHost({ revealPane: (id: unknown) => { reveals.push(id) } })
    try {
      expect(revealItem({ storage } as never, 'land:5', 'session')).toBe('revealed')
    } finally { restore() }
    expect([reveals, (storage.data['rail.focus'] as Rec)['itemId']]).toEqual([['factonio:pane'], 'land:5'])
    m.render()
    m.render()
    await settle()
    const tree = m.render()
    // Folded fifth item: shown, scrolled into view, its hold focused; the request is consumed and the scope kept.
    expect([ids(tree).includes('land:5'), m.focusLog.at(-1), env.scrolls.at(-1)]).toEqual([true, 'Land #45: Item land:5', 'Land #45: Item land:5'])
    expect([storage.data['rail.focus'], storage.data['rail.scope'], segBtn(tree, 'session').node.props['aria-pressed'], env.navigations]).toEqual([null, 'session', 'true', []])
    // A malformed request is ignored; a host without revealPane opens the item on the page instead.
    expect(readRailFocus({ storage: makeStorage({ 'rail.focus': { itemId: ' ', scope: 'session', at: 1 } }) } as never)).toBeNull()
    expect(readRailFocus({ storage: makeStorage({ 'rail.focus': { itemId: 'x', scope: 'elsewhere', at: 1 } }) } as never)).toBeNull()
    const old = patchHost({ revealPane: undefined })
    try {
      expect(revealItem({ storage } as never, 'land:5', 'global')).toBe('navigated')
    } finally { old() }
    expect([env.navigations, storage.data['rail.focus']]).toEqual([['/factonio?tab=inbox&item=land%3A5'], null])
  })

  test('reveal of an item whose form is open: focus leaves the composer for its first field (else Confirm; no action: its head), typed text and form kept; consumed after', async () => {
    const BARE = { ...APPROVE, label: 'Approve plain', inputs: [] }
    // The action-less item sits past the fold: the reveal unfolds it.
    const inbox = { ...COCKPIT_INBOX, items: [item('bare:1', 'approve_design', true, { unit_key: null, actions: [BARE] }), ...COCKPIT_INBOX.items, item('quiet:1', 'approve_design', true, { unit_key: null, title: 'Nothing to press' })] }
    // [variant, item, open its form, where focus lands, the typed text kept, the open form's marker]
    const variants: [string, string, (m: Mounted) => void, string | RegExp, string | null, string | null][] = [
      ['why', 'design:a', m => {
        fire(find(stackItem(m.render(), 'design:a'), byAttr('data-action', 'open-confirm')))
        act(get(stackItem(m.render(), 'design:a'), byAttr('name', 'reason')), 'onChange', { target: { value: 'Ship it' } })
      }, /^fc2-act-.*approve.*-in-reason$/, 'Ship it', 'confirm'],
      ['sha', 'land:1', m => {
        fire(find(stackItem(m.render(), 'land:1'), byAttr('data-action', 'type-sha')))
        act(get(stackItem(m.render(), 'land:1'), byAttr('data-action', 'sha')), 'onChange', { target: { value: 'abc' } })
      }, /^fc2-act-.*-sha$/, 'abc', 'sha'],
      ['zero-input', 'bare:1', m => { fire(find(stackItem(m.render(), 'bare:1'), byAttr('data-action', 'open-confirm'))) }, 'Confirm', null, 'confirm'],
      ['no action', 'quiet:1', m => { m.focusLog.push('elsewhere') }, /Nothing to press/, null, null],
    ]
    for (const [how, id, open, target, typed, marker] of variants) {
      const storage = makeStorage()
      const consumed: string[][] = []
      const set = storage.set
      storage.set = (k, v) => { if (k === 'rail.focus' && v === null) consumed.push([...m.focusLog]); set(k, v) }
      const m = mountRail({ width: 320, storage, answers: cockpit({ [`inbox/session/${S}`]: inbox }) })
      m.render()
      open(m)
      m.render()
      // The owner moves on to the chat composer; an opened form's opener is unmounted, its ref null.
      m.focusLog.push('composer')
      revealItem({ storage } as never, id, 'session')
      m.render()
      m.render()
      await settle()
      const tree = m.render()
      const field = typed === null ? null : get(stackItem(tree, id), n => n.type === 'textarea' || n.type === 'input').props['value']
      const form = marker === null ? null : find(stackItem(tree, id), byAttr('data-action', marker)) !== null
      expect([how, m.focusLog.at(-1), field, form]).toEqual([how, expect.stringMatching(target), typed, marker === null ? null : true])
      expect([how, storage.data['rail.focus'], consumed.length, consumed[0]?.at(-1)]).toEqual([how, null, 1, expect.stringMatching(target)])
      m.unmount()
    }
  })

  test('focusInside: a reveal keeps focus already inside its row, else hands it to the row\'s head', () => {
    const focused: unknown[] = []
    const inside = {} as Node
    const row = { contains: (o: Node | null) => o === inside }
    const head = { focus: () => { focused.push('head') } }
    focusInside(row, head, inside)
    focusInside(null, head, null)
    focusInside({}, head, null)
    expect(focused).toEqual([])
    focusInside(row, head, {} as Node)
    focusInside(row, null, {} as Node)
    expect(focused).toEqual(['head'])
  })

  test('reveal of an item a cached inbox lacks: pending until the fresh read serves it (in the top 3 or past the fold), then unfolded, focused and consumed', async () => {
    const NEW = item('new:1', 'land_change', true, { unit_key: 'pr:7', actions: [{ ...LAND, label: 'Land #7' }] })
    const needs = COCKPIT_INBOX.items.filter(i => i.needs_you)
    for (const [where, fresh] of [['top 3', [needs[0], NEW, ...needs.slice(1)]], ['past the fold', [...needs, NEW]]] as const) {
      const storage = makeStorage()
      const consumed: string[][] = []
      const set = storage.set
      storage.set = (k, v) => { if (k === 'rail.focus' && v === null) consumed.push([...m.focusLog]); set(k, v) }
      let box: Rec = COCKPIT_INBOX
      let arrive: (r: unknown) => void = () => undefined
      const refetch = () => new Promise(r => { arrive = r })
      const answers = cockpit()
      env.queryData = { v2: (o: Opts) => {
        const k = (o.queryKey as QueryKey).slice(2).join('/')
        if (k === `inbox/session/${S}`) return { ...ok(box), refetch }
        return Object.hasOwn(answers, k) ? ok(answers[k]) : LOADING
      } }
      const m = mountArea('pane', { focused: S, storage })
      m.render()
      revealItem({ storage } as never, 'new:1', 'session')
      m.render()
      await settle()
      m.render()
      // The cached list lacks the item: the request stays pending and nothing is focused.
      expect([where, (storage.data['rail.focus'] as Rec)['itemId'], m.focusLog, consumed]).toEqual([where, 'new:1', [], []])
      box = { ...COCKPIT_INBOX, items: fresh }
      arrive({ data: box })
      const tree = m.render()
      expect([where, ids(tree).includes('new:1'), m.focusLog.at(-1), env.scrolls.at(-1)]).toEqual([where, true, 'Land #7: Item new:1', 'Land #7: Item new:1'])
      await settle()
      // Consumed only after the item took focus; past the fold the group stays unfolded.
      const after = m.render()
      expect([where, storage.data['rail.focus'], consumed]).toEqual([where, null, [['Land #7: Item new:1']]])
      expect(get(after, byAttr('data-action', 'fold-needs')).props['aria-expanded']).toBe(where === 'top 3' ? 'false' : 'true')
      m.unmount()
    }
  })

  test('reveal of an item the fresh read confirms absent (closed or elsewhere) expires cleanly; stale lists never expire it', async () => {
    const storage = makeStorage()
    const answers = cockpit()
    let answer: unknown = { data: COCKPIT_INBOX }
    const refetches: number[] = []
    const refetch = () => { refetches.push(1); return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer) }
    env.queryData = { v2: (o: Opts) => {
      const k = (o.queryKey as QueryKey).slice(2).join('/')
      return Object.hasOwn(answers, k) ? { ...ok(answers[k]), refetch } : LOADING
    } }
    const m = mountArea('pane', { focused: S, storage })
    m.render()
    // A fresh answer serving the item only as being handled (not in Needs you) also confirms it absent.
    for (const fresh of [{ data: COCKPIT_INBOX, isSuccess: true, isError: false, error: null }, { data: { ...COCKPIT_INBOX, items: [item('gone:1', 'land_change', false)] } }]) {
      answer = fresh
      revealItem({ storage } as never, 'gone:1', 'session')
      m.render()
      await settle()
      m.render()
      await settle()
      expect([storage.data['rail.focus'], m.focusLog]).toEqual([null, []])
    }
    expect(refetches.length).toBe(2)
    // Without a fresh read (no refetch door) a stale list keeps the request pending instead of dropping it.
    env.queryData = { v2: (o: Opts) => {
      const k = (o.queryKey as QueryKey).slice(2).join('/')
      return Object.hasOwn(answers, k) ? ok(answers[k]) : LOADING
    } }
    revealItem({ storage } as never, 'gone:1', 'session')
    m.render()
    await settle()
    m.render()
    expect((storage.data['rail.focus'] as Rec)['itemId']).toBe('gone:1')
    m.unmount()
  })

  test('reveal survives a failed fresh read (error result or rejection): the recovered feed unfolds and focuses it past the fold', async () => {
    const NEW = item('new:1', 'land_change', true, { unit_key: 'pr:7', actions: [{ ...LAND, label: 'Land #7' }] })
    const failures: [string, (box: unknown) => Promise<unknown>][] = [
      ['error result', box => Promise.resolve({ data: box, isError: true, isSuccess: false, error: new Error('503 offline') })],
      ['rejected', () => Promise.reject(new Error('offline'))],
    ]
    for (const [how, fail] of failures) {
      const storage = makeStorage()
      let box: Rec = COCKPIT_INBOX
      const answers = cockpit()
      env.queryData = { v2: (o: Opts) => {
        const k = (o.queryKey as QueryKey).slice(2).join('/')
        if (k === `inbox/session/${S}`) return { ...ok(box), refetch: () => fail(box) }
        return Object.hasOwn(answers, k) ? ok(answers[k]) : LOADING
      } }
      const m = mountArea('pane', { focused: S, storage })
      m.render()
      revealItem({ storage } as never, 'new:1', 'session')
      m.render()
      await settle()
      m.render()
      await settle()
      m.render()
      // The failed read proves nothing: the request stays pending.
      expect([how, (storage.data['rail.focus'] as Rec)['itemId'], m.focusLog]).toEqual([how, 'new:1', []])
      box = { ...COCKPIT_INBOX, items: [...COCKPIT_INBOX.items, NEW] }
      const tree = m.render()
      expect([how, ids(tree).includes('new:1'), m.focusLog.at(-1), env.scrolls.at(-1)]).toEqual([how, true, 'Land #7: Item new:1', 'Land #7: Item new:1'])
      await settle()
      const after = m.render()
      expect([how, storage.data['rail.focus'], get(after, byAttr('data-action', 'fold-needs')).props['aria-expanded']]).toEqual([how, null, 'true'])
      m.unmount()
    }
  })

  test('a manual scope change (All chats, N more in other chats) cancels a reveal pending after a failed read; a remount keeps the choice', async () => {
    const globalBox = GLOBAL_FOCUS([item('far:1', 'approve_design', true, { workstream: 'other', unit_key: null, in_session: false })])
    const answers = cockpit({ [`workstreams/global/focus/${S}`]: { ...WORKSTREAMS, scope: 'global' }, [`inbox/global/focus/${S}`]: globalBox })
    env.queryData = { v2: (o: Opts) => {
      const k = (o.queryKey as QueryKey).slice(2).join('/')
      return Object.hasOwn(answers, k) ? { ...ok(answers[k]), refetch: () => Promise.reject(new Error('offline')) } : LOADING
    } }
    for (const control of ['scope', 'other-chats']) {
      const storage = makeStorage({ 'rail.scope': 'global' })
      const m = mountArea('pane', { focused: S, storage })
      m.render()
      revealItem({ storage } as never, 'gone:1', 'session')
      m.render()
      await settle()
      const before = m.render()
      expect([control, (storage.data['rail.focus'] as Rec)['itemId'], storage.data['rail.scope'], segBtn(before, 'session').node.props['aria-pressed']]).toEqual([control, 'gone:1', 'session', 'true'])
      fire(control === 'scope' ? segBtn(before, 'global') : hit(before, byAttr('data-action', 'other-chats')))
      m.render()
      await settle()
      const tree = m.render()
      expect([control, segBtn(tree, 'global').node.props['aria-pressed'], storage.data['rail.scope'], storage.data['rail.focus']]).toEqual([control, 'true', 'global', null])
      m.unmount()
      const again = mountArea('pane', { focused: S, storage })
      again.render()
      await settle()
      expect([control, segBtn(again.render(), 'global').node.props['aria-pressed']]).toEqual([control, 'true'])
      again.unmount()
    }
  })

  test('a reveal pending after a failed read expires once a later settled successful read lacks the item; stale or in-flight reads keep it', async () => {
    const storage = makeStorage()
    const answers = cockpit()
    let feed: Rec = {}
    env.queryData = { v2: (o: Opts) => {
      const k = (o.queryKey as QueryKey).slice(2).join('/')
      if (k === `inbox/session/${S}`) return { ...ok(COCKPIT_INBOX), ...feed, refetch: () => Promise.reject(new Error('offline')) }
      return Object.hasOwn(answers, k) ? ok(answers[k]) : LOADING
    } }
    const m = mountArea('pane', { focused: S, storage })
    m.render()
    revealItem({ storage } as never, 'gone:1', 'session')
    m.render()
    await settle()
    const at = (storage.data['rail.focus'] as Rec)['at'] as number
    for (const notYet of [{ isSuccess: true, dataUpdatedAt: at - 1 }, { isSuccess: true, isFetching: true, dataUpdatedAt: at + 1 }, { isSuccess: false, isError: true, dataUpdatedAt: at + 1 }]) {
      feed = notYet
      m.render()
      await settle()
      m.render()
      expect([notYet, (storage.data['rail.focus'] as Rec)['itemId']]).toEqual([notYet, 'gone:1'])
    }
    feed = { isSuccess: true, isFetching: false, dataUpdatedAt: at + 1 }
    m.render()
    await settle()
    m.render()
    await settle()
    expect([storage.data['rail.focus'], m.focusLog, segBtn(m.render(), 'session').node.props['aria-pressed']]).toEqual([null, [], 'true'])
    m.unmount()
  })

  test('↗ contract: every link in the sidebar carries ↗; scope, folds, disclosures and item toggles never navigate', () => {
    const m = mountRail({ width: 320, answers: cockpit() })
    fire(find(m.render(), byAttr('data-action', 'fold-needs')))
    for (const id of ['land:1', 'design:a', 'reply:1', 'pub:1', 'land:5']) fire(find(stackItem(m.render(), id), byAttr('data-action', 'toggle-item')))
    fire(find(get(m.render(), hasCls('fc2-handled')), hasCls('fc2-disc-btn')))
    fire(find(get(m.render(), hasCls('fc2-handled')), byAttr('data-action', 'toggle-item')))
    fire(segBtn(m.render(), 'all'))
    toggleUnit(m, 'pr:1')
    fire(segBtn(m.render(), 'global'))
    fire(segBtn(m.render(), 'session'))
    const tree = m.render()
    expect(env.navigations).toEqual([])
    const anchors = findAll(tree, n => n.type === 'a').map(h => normText(h.node))
    expect(anchors.length).toBeGreaterThan(5)
    expect(anchors.filter(t => !t.endsWith('↗'))).toEqual([])
  })
})

// --- Beacon popover ---------------------------------------------------------------------------------

const GLOBAL_INBOX = { scope: 'global', version: 'g', summary: { need_you_count: 2, running_count: 9, preview: [] }, items: [
  item('land:1', 'land_change', true), item('harness:acme', 'approve_harness', true, { workstream: null, unit_key: null }), item('fyi:2', 'land_change', false, { context: null }),
] }
const RUNNING = { scope: 'global', next_cursor: null, has_more: false, total_count: 2, counts: {}, workstreams: [
  ws('r1', 'in_progress', Array.from({ length: 6 }, (_, i) => unit(`a${i}`, 'running')).concat([unit('q', 'queued')])),
  ws('r2', 'in_progress', Array.from({ length: 3 }, (_, i) => unit(`b${i}`, 'running'))),
] }
const BEACON_ATT = { need_you_count: 2, running_count: 9, preview: [] }
const BEACON_LABEL = 'Factonio: 2 need you · 9 running. Open the global inbox'
const beaconAnswers = (o: Answers = {}): Answers => ({ status: status(BEACON_ATT), 'meta/taxonomy': TAXONOMY, 'inbox/global': GLOBAL_INBOX, 'workstreams/global/in_progress': RUNNING, ...o })
const beaconBtn = (tree: unknown) => get(tree, hasCls('fc2-beacon'))
const revealRows = (tree: unknown) => findAll(tree, byAttr('data-action', 'reveal-item')).map(h => [h.node.type, h.node.props['data-id'], h.node.props['href']])
const revealRow = (tree: unknown, id: string) => hit(tree, n => n.props['data-action'] === 'reveal-item' && n.props['data-id'] === id)

function openBeacon(answers: Answers = beaconAnswers(), opts: Parameters<typeof mountArea>[1] = {}) {
  serve(answers)
  const m = mountArea('status-pill', opts)
  fire(find(m.render(), hasCls('fc2-beacon')))
  return { m, tree: m.render() }
}

/** Run `fn` with `host.revealPane` recording its pane ids (or absent, for an older host). */
function withReveal<T>(fn: (reveals: unknown[]) => T, supported = true): T {
  const reveals: unknown[] = []
  const restore = patchHost({ revealPane: supported ? (id: unknown) => { reveals.push(id) } : undefined })
  try { return fn(reveals) } finally { restore() }
}

describe('Beacon global Inbox popover', () => {
  test('need-you rows are reveal buttons (no href, no ↗); Being handled, Running · N (at most 8) and Open page keep ↗ links', () => {
    const { tree } = openBeacon()
    const pop = get(tree, byAttr('role', 'dialog'))
    expect([beaconBtn(tree).props['aria-expanded'], beaconBtn(tree).props['aria-haspopup']]).toEqual(['true', 'dialog'])
    expect(findAll(pop, n => n.type === 'h2' || n.type === 'h3').map(h => normText(h.node))).toEqual(['2 need you', 'Being handled · nothing needed from you', 'Running · 9'])
    // D2: a needs-you row reveals the item in the sidebar; only a link carrying ↗ changes the canvas.
    expect(revealRows(pop)).toEqual([['button', 'land:1', undefined], ['button', 'harness:acme', undefined]])
    expect(findAll(pop, byAttr('data-action', 'reveal-item')).map(h => normText(h.node))).toEqual(['Ready to land Item land:1 ctx land:1', 'approve_harness Item harness:acme ctx harness:acme'])
    const hrefs = findAll(pop, n => n.type === 'a' && String(n.props['className']).includes('fc2-pop-row')).map(h => h.node.props['href'])
    // K6: a being-handled row opens where it is watched (the Inspector).
    expect(hrefs[0]).toBe('/factonio?tab=workstreams&ws=alpha&unit=pr%3A1')
    expect(hrefs.length).toBe(1 + 8)
    const anchors = findAll(pop, n => n.type === 'a').map(h => normText(h.node))
    expect([anchors.filter(t => !t.endsWith('↗')), link(pop, 'Open page').props['href']]).toEqual([[], '/factonio?tab=inbox'])
    // S1: a running unit's spine names the four unit stages, never the framing stage.
    expect(String(findAll(pop, hasCls('fc2-spine'))[0]?.node.props['aria-label'])).toMatch(/^Build \w+, Mechanical Verification \w+, AI Verification \w+, Merge Gate \w+$/)
    expect(normText(pop)).toContain('and 1 more in Workstreams')
    expect(normText(pop)).toContain('Ready to land Item land:1 ctx land:1')
  })

  test('Running · N is the served /status running_count, never page 1 of the paginated list', () => {
    const page = { ...RUNNING, has_more: true, next_cursor: 'c50', total_count: 65, workstreams: Array.from({ length: 50 }, (_, i) => ws(`w${i}`, 'in_progress', [unit(`u${i}`, 'running')])) }
    const { tree } = openBeacon(beaconAnswers({ status: status({ ...BEACON_ATT, running_count: 65 }), 'workstreams/global/in_progress': page }))
    const pop = get(tree, byAttr('role', 'dialog'))
    expect(findAll(pop, n => n.type === 'h3').map(h => normText(h.node))).toContain('Running · 65')
    expect(link(pop, 'and 57 more in Workstreams').props['href']).toBe('/factonio?tab=workstreams&status=in_progress')
    // A stale count lower than what is listed still points at the rest while the server says has_more.
    const stale = openBeacon(beaconAnswers({ status: status({ ...BEACON_ATT, running_count: 3 }), 'workstreams/global/in_progress': page })).tree
    expect(link(get(stale, byAttr('role', 'dialog')), 'More in Workstreams').props['href']).toBe('/factonio?tab=workstreams&status=in_progress')
  })

  test('a needs-you row closes and reveals the item in the sidebar (This chat when served in_session, else All chats), never navigating', () => {
    const inbox = { ...GLOBAL_INBOX, items: [item('land:1', 'land_change', true, { in_session: true }), item('harness:acme', 'approve_harness', true, { in_session: false }), item('far:9', 'land_change', true, { in_session: null })] }
    for (const [id, scope] of [['land:1', 'session'], ['harness:acme', 'global'], ['far:9', 'global']] as const) {
      const storage = makeStorage()
      const { m, tree } = openBeacon(beaconAnswers({ 'inbox/global': inbox }), { storage })
      withReveal(reveals => {
        fire(revealRow(tree, id))
        expect([id, reveals, env.navigations, storage.data['rail.focus']]).toEqual([id, ['factonio:pane'], [], { itemId: id, scope, at: expect.any(Number) }])
      })
      // Closed without taking focus back: the sidebar item takes it.
      expect([find(m.render(), byAttr('role', 'dialog')), m.focusLog.at(-1)]).toEqual([null, 'dialog'])
    }
    // A host that cannot reveal panes opens the item on the page instead.
    const storage = makeStorage()
    const { m, tree } = openBeacon(beaconAnswers({ 'inbox/global': inbox }), { storage })
    withReveal(reveals => { fire(revealRow(tree, 'harness:acme')); expect(reveals).toEqual([]) }, false)
    expect([env.navigations, storage.data['rail.focus'], find(m.render(), byAttr('role', 'dialog'))]).toEqual([['/factonio?tab=inbox&item=harness%3Aacme'], undefined, null])
  })

  test('a ↗ row navigates and closes; Escape and an outside pointer close and restore focus to the Beacon', async () => {
    let { m, tree } = openBeacon()
    fire(find(tree, n => n.type === 'a' && normText(n).startsWith('Item fyi:2')))
    tree = m.render()
    expect([env.navigations, find(tree, byAttr('role', 'dialog'))]).toEqual([['/factonio?tab=workstreams&ws=alpha&unit=pr%3A1'], null])
    ;({ m, tree } = openBeacon())
    expect(m.focusLog.at(-1)).toBe('dialog')
    keydown(get(tree, byAttr('role', 'dialog')), 'Escape')
    tree = m.render()
    expect([find(tree, byAttr('role', 'dialog')), m.focusLog.at(-1)]).toEqual([null, BEACON_LABEL])
    const listeners: Record<string, (e: unknown) => void> = {}
    const doc = globalThis.document as unknown as Rec
    const body = { tag: 'BODY' }
    doc['body'] = body
    doc['addEventListener'] = (type: string, fn: (e: unknown) => void) => { listeners[type] = fn }
    doc['removeEventListener'] = (type: string) => { Reflect.deleteProperty(listeners, type) }
    // A pointer on non-focusable chat text: the browser's own mousedown then drops focus to BODY.
    const outside = (activeAfter: unknown, label: string) => {
      must(listeners['pointerdown'], 'pointerdown listener')({ target: {} })
      doc['activeElement'] = activeAfter
      m.focusLog.push(label)
    }
    try {
      ;({ m, tree } = openBeacon())
      outside(body, 'BODY')
      await tick()
      tree = m.render()
      expect([find(tree, byAttr('role', 'dialog')), m.focusLog.at(-1), Object.keys(listeners)]).toEqual([null, BEACON_LABEL, []])
      // A pointer onto another focusable control keeps that focus.
      ;({ m, tree } = openBeacon())
      outside({ tag: 'INPUT' }, 'composer')
      await tick()
      expect([find(m.render(), byAttr('role', 'dialog')), m.focusLog.at(-1)]).toEqual([null, 'composer'])
    } finally {
      for (const k of ['addEventListener', 'removeEventListener', 'activeElement', 'body']) Reflect.deleteProperty(doc, k)
    }
  })

  test('attention: null with v2_inbox is a temporarily unavailable store, not an older backend; previews are guarded', () => {
    serve({ status: status(null) })
    const gone = beaconBtn(mountArea('status-pill').render())
    expect([gone.props['data-state'], gone.props['title']]).toEqual(['unavailable', 'Factonio counts are temporarily unavailable; retrying.'])
    serve({ status: status(ATT(1), ['v2_refresh']) })
    const old = beaconBtn(mountArea('status-pill').render())
    expect([old.props['data-state'], old.props['title']]).toEqual(['unsupported', 'The Beacon needs a newer Factonio backend.'])
    expect(beaconTitle({ need_you_count: 1, running_count: 0, audit_count: 0, preview: null as never, outside_need_you_count: null })).toBe('1 needs you · nothing running')
    // The popover of an older backend names what is missing instead of probing.
    const { tree } = openBeacon({ status: status(ATT(1), ['v2_inbox']) })
    expect(normText(get(tree, byAttr('role', 'dialog')))).toContain('The global Inbox needs a newer Factonio backend.')
  })
})

// --- ::your-turn ---------------------------------------------------------------------------------------

function renderYourTurn(props: Rec, ctx: Rec = {}, opts: { focused?: string | null; storage?: Storage } = {}) {
  const yt = must(registerPlugin({ ctx, ...opts }).regs.find(r => r.id === 'your-turn'))
  const hooks = new Hooks()
  const render = () => { env.hooks = hooks; const t = expand((yt.data as { render: (p: unknown) => unknown }).render(props)); hooks.flush(); return t }
  return render
}

describe('::your-turn card', () => {
  test('step, where and command (host clipboard door) plus this session\'s items: needs-you reveal in the sidebar, the rest ↗ the Inspector', async () => {
    serve({ status: status(ATT(2)), 'meta/taxonomy': TAXONOMY, [`inbox/session/${S}`]: SESSION_INBOX })
    const copied: string[] = []
    const render = renderYourTurn({ attrs: { do: 'Rotate key', where: 'terminal', cmd: 'vault rotate' }, sessionId: S }, { os: { writeClipboard: async (t: string) => { copied.push(t); return true } } })
    const tree = render()
    expect(normText(get(tree, hasCls('fc2-yt-head')))).toBe('Your turn kept in step with the Inbox')
    expect(normText(get(tree, hasCls('fc2-yt-step')))).toBe('Rotate key terminal')
    const copy = fire(find(tree, byAttr('data-action', 'copy')))
    await Promise.all(copy.results)
    await tick()
    expect([copied, env.notifications.at(-1)]).toEqual([['vault rotate'], { kind: 'info', message: 'Copied command' }])
    const list = get(tree, hasCls('fc2-yt-items'))
    expect(revealRows(list)).toEqual([['button', 'land:1', undefined], ['button', 'design:a', undefined]])
    expect(findAll(list, byAttr('data-action', 'reveal-item')).map(h => normText(h.node))).toEqual(['Ready to land Item land:1', 'Approve design Item design:a'])
    expect(findAll(list, n => n.type === 'a').map(h => [normText(h.node), h.node.props['href']])).toEqual([['Item fyi:1 ↗', '/factonio?tab=workstreams&ws=alpha&unit=pr%3A1']])
    serve({ status: status(ATT(0)), [`inbox/session/${S}`]: { ...SESSION_INBOX, items: [] } })
    expect(normText(renderYourTurn({ attrs: { do: 'x' }, sessionId: S })())).toContain('Nothing is waiting on you in this session.')
    // No v2_inbox: the step card still works, without the list.
    serve({ status: status(ATT(0), []) })
    const old = renderYourTurn({ attrs: { do: 'x' }, sessionId: S })()
    expect([find(old, hasCls('fc2-yt-items')), find(old, byAttr('data-action', 'mark-done')) !== null]).toEqual([null, true])
  })

  test('a needs-you row reveals in the sidebar (This chat for the focused chat\'s card, else All chats); Mark Done stays', async () => {
    serve({ status: status(ATT(2)), 'meta/taxonomy': TAXONOMY, [`inbox/session/${S}`]: SESSION_INBOX })
    for (const [focused, scope] of [[S, 'session'], ['sess_other', 'global'], [null, 'global']] as const) {
      const storage = makeStorage()
      const tree = renderYourTurn({ attrs: { do: 'Rotate key' }, sessionId: S }, {}, { focused, storage })()
      withReveal(reveals => {
        fire(revealRow(tree, 'design:a'))
        expect([focused, reveals, env.navigations, storage.data['rail.focus']]).toEqual([focused, ['factonio:pane'], [], { itemId: 'design:a', scope, at: expect.any(Number) }])
      })
    }
    // No directive session: the focused chat's list, revealed in This chat.
    const storage = makeStorage()
    const render = renderYourTurn({ attrs: { do: 'Rotate key' } }, {}, { focused: S, storage })
    withReveal(() => { fire(revealRow(render(), 'land:1')) })
    expect((storage.data['rail.focus'] as Rec)['scope']).toBe('session')
    // An older host opens the item on the page; Mark Done still prefills the reply.
    withReveal(() => { fire(revealRow(render(), 'land:1')) }, false)
    expect(env.navigations).toEqual(['/factonio?tab=inbox&item=land%3A1'])
    const drafts: string[] = []
    const restore = patchHost({ composer: { setDraft: async (_s: unknown, t: string) => { drafts.push(t); return true } } })
    try {
      await Promise.all(fire(find(render(), byAttr('data-action', 'mark-done'))).results)
      await tick()
    } finally { restore() }
    expect([drafts, get(render(), byAttr('data-action', 'mark-done')).props['data-state']]).toEqual([['Done: Rotate key.'], 'composer'])
  })

  test('a failed, loading or older-backend /status is surfaced, never collapsed into an empty card', () => {
    const states = (tree: unknown) => findAll(tree, n => typeof n.props['data-state'] === 'string' && hasCls('fc2-state')(n)).map(h => h.node.props['data-state'])
    env.queryData = { v2: (o: Opts) => ((o.queryKey as QueryKey).slice(2).join('/') === 'status'
      ? { data: undefined, isLoading: false, isError: true, error: { status: 503, body: { detail: { code: 'unavailable', message: 'Factonio is restarting.' } } } }
      : LOADING) }
    const down = renderYourTurn({ attrs: { do: 'x' }, sessionId: S })()
    expect([states(down), normText(get(down, byAttr('role', 'alert')))]).toEqual([['error'], 'Factonio is restarting.'])
    expect(find(down, byAttr('data-action', 'mark-done'))).not.toBeNull()
    serve({})
    expect(states(renderYourTurn({ attrs: { do: 'x' }, sessionId: S })())).toEqual(['loading'])
    for (const caps of [[], ['v2_workstreams']]) {
      serve({ status: status(ATT(0), caps) })
      const old = renderYourTurn({ attrs: { do: 'x' }, sessionId: S })()
      expect([states(old), get(old, byAttr('data-state', 'unsupported')).props['data-missing']]).toEqual([['unsupported'], 'v2_inbox'])
      expect(normText(old)).toContain('This session\'s Inbox list needs a newer Factonio backend.')
    }
  })
})

// --- ambient -> sidebar (end to end) ------------------------------------------------------------------

describe('ambient rows act in the sidebar', () => {
  const AMBIENT_GLOBAL = { ...GLOBAL_INBOX, items: COCKPIT_INBOX.items.map(i => ({ ...i, in_session: true })) }
  const answers = () => cockpit({ 'inbox/global': AMBIENT_GLOBAL, 'workstreams/global/in_progress': RUNNING })
  /** Click `id` on one ambient producer mounted beside the rail on the same `ctx.storage`. */
  const producers: [string, (storage: Storage, id: string) => void][] = [
    ['beacon', (storage, id) => { fire(revealRow(openBeacon(answers(), { focused: S, storage }).tree, id)) }],
    ['your-turn', (storage, id) => { fire(revealRow(renderYourTurn({ attrs: { do: 'x' }, sessionId: S }, {}, { focused: S, storage })(), id)) }],
  ]

  test('a Beacon or ::your-turn row reveals the sidebar, writes rail.focus, never navigates; the rail unfolds, scrolls and focuses the item once', async () => {
    for (const [name, click] of producers) {
      // The rail sits on All chats; the reveal switches it to This chat, where the item is served.
      const storage = makeStorage({ 'rail.scope': 'global' })
      const rail = mountRail({ width: 320, storage, answers: answers() })
      expect([name, find(rail.render(), byAttr('data-id', 'land:5'))]).toEqual([name, null])
      const seen: unknown[] = []
      const set = storage.set
      storage.set = (k, v) => { if (k === 'rail.focus') seen.push(v); set(k, v) }
      withReveal(reveals => {
        click(storage, 'land:5')
        expect([name, reveals, env.navigations]).toEqual([name, ['factonio:pane'], []])
      })
      rail.render()
      rail.render()
      await settle()
      const tree = rail.render()
      // The folded fifth item: shown, scrolled into view, its hold focused; the request written once, then consumed.
      expect([name, ids(tree).includes('land:5'), rail.focusLog.at(-1), env.scrolls.at(-1)]).toEqual([name, true, 'Land #45: Item land:5', 'Land #45: Item land:5'])
      expect([name, seen, storage.data['rail.scope'], segBtn(tree, 'session').node.props['aria-pressed'], env.navigations])
        .toEqual([name, [{ itemId: 'land:5', scope: 'session', at: expect.any(Number) }, null], 'session', 'true', []])
      rail.unmount()
    }
  })

  test('a row whose sidebar form is open moves focus from the composer to its field, keeping the typed text and the form', async () => {
    for (const [name, click] of producers) {
      const storage = makeStorage()
      const rail = mountRail({ width: 320, storage, answers: answers() })
      rail.render()
      fire(find(stackItem(rail.render(), 'land:1'), byAttr('data-action', 'type-sha')))
      act(get(stackItem(rail.render(), 'land:1'), byAttr('data-action', 'sha')), 'onChange', { target: { value: 'abc' } })
      rail.render()
      rail.focusLog.push('composer')
      withReveal(() => { click(storage, 'land:1') })
      rail.render()
      rail.render()
      await settle()
      const row = stackItem(rail.render(), 'land:1')
      expect([name, rail.focusLog.at(-1), get(row, byAttr('data-action', 'sha')).props['value'], storage.data['rail.focus'], env.navigations])
        .toEqual([name, expect.stringMatching(/^fc2-act-.*-sha$/), 'abc', null, []])
      rail.unmount()
    }
  })
})
