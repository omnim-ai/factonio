// Unit 6 (`v2-rail-beacon-directives`): the session watch rail (`/v2/workstreams` + `/v2/inbox` scoped to the
// focused session), its master–detail from 560px and no-session state, the Beacon's global Inbox popover and the
// `::your-turn` card kept in step with the Inbox. No JSX: views load after ./harness mocks the jsx-runtime.
import { afterEach, describe, expect, spyOn, test } from 'bun:test'
import type { QueryKey, UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { byAttr, env, find, findAll, fire, get, hasCls, keydown, makeStorage, mountArea, must, normText, registerPlugin, Hooks, expand, tick } from './harness'

const { beaconTitle } = await import('../views/ambient/Beacon')
const { liveSeconds } = await import('../views/rail/railData')
const { STYLES } = await import('../styles/styles')
const { WATERMARK_MASK } = await import('../styles/watermark.generated')

type Rec = Record<string, unknown>
type Opts = UseQueryOptions<unknown>

const S = 'sess_rail'
const CAPS = ['v2_events', 'v2_inbox', 'v2_workstreams', 'v2_refresh']
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

const TAXONOMY = {
  version: '1', decision_types: [], results: [], categories: [], phases: [], workstream_statuses: [],
  // Served like the backend: the framing stage first, then the four unit stages a spine names (S1).
  stages: [{ code: 'framing', label: 'Define / Design' }, { code: 'build', label: 'Build' }, { code: 'mechanical_verification', label: 'Mechanical Verification' }, { code: 'ai_verification', label: 'AI Verification' }, { code: 'merge_gate', label: 'Merge Gate' }],
  inbox_kinds: [{ code: 'land_change', label: 'Ready to land' }, { code: 'approve_design', label: 'Approve design' }],
}
const unit = (key: string, state: string, title = `Unit ${key}`) => ({ key, title, state, spine: ['pass', 'pass', state === 'running' ? 'running' : 'pending', 'pending'] })
const ws = (workstream: string, status: string, units: Rec[], o: Rec = {}) => ({
  workstream, title: `WS ${workstream}`, repo: 'acme', mode: 'feature', status, status_label: status === 'needs_you' ? 'Needs you' : status, tone: 'warn',
  framing: { define: 'done', design: 'done' }, planned_units: units.length, done_units: 0, running_count: 0, needs_you_count: 0,
  latest_activity_ms: 1, created_ms: 1, version: 'v', units, ...o,
})
const MERGED = [unit('m1', 'merged'), unit('m2', 'merged'), unit('m3', 'merged')]
const WORKSTREAMS = {
  scope: 'session', next_cursor: null, has_more: false, total_count: 3, counts: { needs_you: 1, attention: 0, in_progress: 1, waiting: 0, done: 1 },
  workstreams: [
    ws('alpha', 'needs_you', [unit('pr:1', 'gate_wait', 'Land me'), unit('pr:2', 'running', 'Busy one')]),
    ws('beta', 'in_progress', [...MERGED, unit('pr:9', 'queued')]),
    ws('gamma', 'done', [unit('m4', 'merged'), unit('m5', 'merged')]),
  ],
}
const item = (id: string, kind: string, needs: boolean, o: Rec = {}) => ({
  id, kind, needs_you: needs, title: `Item ${id}`, sentence: 's', context: `ctx ${id}`, workstream: 'alpha', unit_key: 'pr:1', repo: 'acme',
  card_id: null, created_ms: 1, deep_link: '/v2/workstreams/alpha', actions: [], ...o,
})
const SESSION_INBOX = { scope: 'session', version: 'i', summary: { need_you_count: 2, running_count: 1, preview: [] }, items: [item('land:1', 'land_change', true), item('design:a', 'approve_design', true, { unit_key: null }), item('fyi:1', 'land_change', false)] }
const status = (attention: unknown, caps: string[] = CAPS) => ({ ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: caps, attention })
const ATT = (need: number) => ({ need_you_count: need, running_count: 1, preview: [] })
const DETAIL = (anchorMs: number) => ({
  ...ws('alpha', 'needs_you', []), arenas: [], actions: [],
  units: [
    { ...unit('pr:1', 'gate_wait', 'Land me'), badge: 'Ready', tone: 'warn', change: null, checks: [], merge_gate: null, rounds: [], panel: null, countersign: null, actions: [], active_seconds: 10, wall_seconds: 10, anchor_epoch_ms: null, live_anchors_ms: [],
      stage_flow: [{ stage: 'build', label: 'Build', status: 'pass', started_ms: 0, ended_ms: 90_000 }, { stage: 'merge_gate', label: 'Merge Gate', status: 'running', started_ms: 90_000, ended_ms: null }] },
    { ...unit('pr:2', 'running', 'Busy one'), badge: 'Running', tone: 'info', change: null, checks: [], merge_gate: null, rounds: [], panel: null, countersign: null, actions: [], active_seconds: 3600, wall_seconds: 3600, anchor_epoch_ms: anchorMs, live_anchors_ms: [anchorMs], stage_flow: [] },
  ],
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

function mountRail(opts: { focused?: string | null; width?: number; answers?: Answers; rest?: (p: string, o?: unknown) => unknown } = {}): Mounted {
  if (opts.width !== undefined) withWidth(opts.width)
  serve(opts.answers ?? sessionAnswers())
  return mountArea('pane', { focused: opts.focused === undefined ? S : opts.focused, storage: makeStorage(), ...(opts.rest ? { rest: opts.rest } : {}) })
}

const sections = (tree: unknown) => findAll(tree, n => n.type === 'section' && typeof n.props['data-ws'] === 'string').map(h => h.node)
const wsIds = (tree: unknown) => sections(tree).map(n => n.props['data-ws'])
const section = (tree: unknown, id: string) => get(tree, n => n.type === 'section' && n.props['data-ws'] === id, `workstream ${id}`)
const rows = (n: unknown) => findAll(n, byAttr('data-action', 'open-unit')).map(h => h.node.props['data-unit'])
const link = (tree: unknown, text: string) => get(tree, n => n.type === 'a' && normText(n).startsWith(text), `link ${text}`)
const hit = (tree: unknown, pred: (n: HostNode) => boolean) => must(find(tree, pred), 'target')
const segBtn = (tree: unknown, v: string) => hit(tree, n => n.props['className'] === 'fc2-seg-btn' && n.props['data-value'] === v)

describe('session watch rail', () => {
  test('header, scoped reads, Active · All with served counts, and the filter persists', async () => {
    const m = mountRail()
    let tree = m.render()
    expect(normText(get(tree, hasCls('fc2-rail-title')))).toBe('Factonio · sess_rail All workstreams ↗')
    expect(link(tree, 'All workstreams').props['href']).toBe('/factonio?tab=workstreams')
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

  test('pinned Needs you: taxonomy kind badges linking to the Inbox item, plus "K more outside this session"', () => {
    const m = mountRail()
    const tree = m.render()
    const needs = get(tree, hasCls('fc2-needs'))
    expect(findAll(needs, n => n.type === 'li').map(h => normText(h.node))).toEqual(['Ready to land Item land:1 ↗', 'Approve design Item design:a ↗'])
    expect(link(needs, 'Ready to land').props['href']).toBe('/factonio?tab=inbox&item=land%3A1')
    fire(find(needs, n => n.type === 'a' && normText(n).startsWith('Approve design')))
    expect(env.navigations).toEqual(['/factonio?tab=inbox&item=design%3Aa'])
    // Global 5 need you, this session 2: three more elsewhere, linking to the global Inbox.
    expect(link(tree, '3 more outside this session').props['href']).toBe('/factonio?tab=inbox')
    serve(sessionAnswers({ status: status(ATT(2)) }))
    expect(find(m.render(), n => normText(n).includes('outside this session'))).toBeNull()
  })

  test('one-line unit rows: spine, need badge, the stock spinner and live elapsed only while running', () => {
    const now = spyOn(performance, 'now').mockReturnValue(3_700)
    const m = mountRail()
    const tree = m.render()
    const alpha = section(tree, 'alpha')
    const row = (key: string) => get(alpha, n => n.props['data-action'] === 'open-unit' && n.props['data-unit'] === key)
    expect(get(row('pr:1'), byAttr('role', 'img')).props['aria-label']).toBe('Build passed, Mechanical Verification passed, AI Verification waiting, Merge Gate waiting')
    expect(normText(row('pr:1'))).toBe('Land me Ready to land')
    expect(normText(row('pr:2'))).toBe('Busy one 1h 0m')
    // Every spinner (the spine's running step and the right slot) is an image named "Running"; the spine keeps its aggregate name.
    expect(findAll(tree, byAttr('data-glyph', 'spinner')).map(h => [h.node.props['role'], h.node.props['aria-label'], h.node.props['aria-hidden']])).toEqual(Array(2).fill(['img', 'Running', undefined]))
    expect(get(row('pr:2'), hasCls('fc2-spine')).props['aria-label']).toContain('running')
    const spin = findAll(row('pr:2'), byAttr('aria-label', 'Running'))[1]!.node
    expect([spin.props['className'], spin.props['viewBox'], spin.props['role'], spin.props['style']]).toEqual(['fc2-g fc2-spin', '0 0 10 10', 'img', { animationDelay: '-100ms' }])
    expect(findAll(spin, n => n.type === 'circle' || n.type === 'path').map(h => h.node.props)).toEqual([
      { cx: 5, cy: 5, fill: 'none', r: 4, stroke: 'currentColor', strokeOpacity: 0.25, strokeWidth: 1.6, children: null },
      { d: 'M5 1a4 4 0 0 1 4 4', fill: 'none', stroke: 'currentColor', strokeLinecap: 'round', strokeWidth: 1.6, children: null },
    ])
    // Phase-locked at mount: a later render keeps the same negative delay, so the rotation never restarts.
    now.mockReturnValue(5_000)
    expect(findAll(section(m.render(), 'alpha'), byAttr('data-glyph', 'spinner')).map(h => h.node.props['style'])).toEqual([{ animationDelay: '-100ms' }, { animationDelay: '-100ms' }])
    now.mockRestore()
    expect(find(get(row('pr:1'), n => n.type === 'span' && n.props['className'] === 'fc2-badge fc2-badge--sm'), byAttr('data-glyph', 'spinner'))).toBeNull()
    expect(normText(get(alpha, hasCls('fc2-frame')))).toBe('Define · done Design · done 2 units')
    expect(liveSeconds({ active_seconds: 10, live_anchors_ms: [1_000, 3_000] }, 5_000)).toBe(16)
  })


  test('styles: the spinner turns 1.2s and stops for reduced motion or paused renderers; idle states carry the watermark', () => {
    const rule = (sel: string) => must(STYLES.split('\n').find(l => l.startsWith(`${sel} {`)), sel)
    expect(rule('.fc2-spin')).toContain('transform-origin: 50% 50%; animation: fc2-spin 1.2s linear infinite;')
    expect(rule(':root[data-renderer-animations-paused] .fc2-spin')).toContain('animation: none !important;')
    expect(STYLES).toMatch(/@media \(prefers-reduced-motion: reduce\) \{[^@]*\n {2}\.fc2-spin \{ animation: none; \}/)
    expect(STYLES).not.toMatch(/fc2-rs\b/)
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
    expect([menu(tree).props['aria-expanded'], findAll(section(tree, 'alpha'), byAttr('role', 'menuitem')).map(h => normText(h.node))]).toEqual(['true', ['Open in Workstreams', 'Archive']])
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

  test('from 560px a master–detail pane shows the selected unit; narrower, a row opens the Inspector', () => {
    const wide = mountRail({ width: 600 })
    wide.render()
    let tree = wide.render()
    const detail = get(tree, hasCls('fc2-rd'))
    // Default selection: the unit that needs you.
    expect(normText(get(detail, hasCls('fc2-rd-title')))).toBe('Land me')
    expect(findAll(detail, n => n.props['data-stage'] !== undefined && n.type === 'li').map(h => normText(h.node))).toEqual(['Build 1m 30s', 'Merge Gate running'])
    expect(link(detail, 'Open in Inspector').props['href']).toBe('/factonio?tab=workstreams&ws=alpha&unit=pr%3A1')
    expect(link(detail, 'Ready to land in Inbox').props['href']).toBe('/factonio?tab=inbox&item=land%3A1')
    fire(find(section(tree, 'alpha'), n => n.props['data-unit'] === 'pr:2'))
    tree = wide.render()
    expect([env.navigations, normText(get(get(tree, hasCls('fc2-rd')), hasCls('fc2-rd-title')))]).toEqual([[], 'Busy one'])
    expect(get(section(tree, 'alpha'), n => n.props['data-unit'] === 'pr:2').props['aria-current']).toBe('true')
    Reflect.deleteProperty(globalThis, 'ResizeObserver')
    const narrow = mountRail({ width: 320 })
    narrow.render()
    tree = narrow.render()
    expect(find(tree, hasCls('fc2-rd'))).toBeNull()
    fire(find(section(tree, 'alpha'), n => n.props['data-unit'] === 'pr:2'))
    expect(env.navigations).toEqual(['/factonio?tab=workstreams&ws=alpha&unit=pr%3A2'])
  })

  test('no focused session: other sessions\' need-you workstreams and Browse all workstreams, never the v1 empty state', () => {
    const list = { ...WORKSTREAMS, scope: 'global', total_count: 1, workstreams: [ws('other', 'needs_you', [], { status_label: 'Needs you' })] }
    for (const focused of [null, '   ']) {
      const tree = mountRail({ focused, answers: { status: status(ATT(1)), 'workstreams/global/needs_you': list } }).render()
      const text = normText(tree)
      expect(text).toContain('No session focused')
      expect(text).not.toContain('No Factonio cards yet')
      expect(link(tree, '1 workstream in another session needs you').props['href']).toBe('/factonio?tab=inbox')
      expect(link(tree, 'WS other').props['href']).toBe('/factonio?tab=workstreams&ws=other')
      expect(link(tree, 'Browse all workstreams').props['href']).toBe('/factonio?tab=workstreams')
    }
    const calm = mountRail({ focused: null, answers: { status: status(ATT(0)), 'workstreams/global/needs_you': { ...list, total_count: 0, workstreams: [] } } }).render()
    expect(normText(calm)).toContain('Nothing needs you in any session.')
  })

  test('an older backend gets the per-surface notice instead of the rail', () => {
    const tree = mountRail({ answers: { status: status(ATT(0), ['v2_inbox']) } }).render()
    expect(get(tree, byAttr('data-state', 'unsupported')).props['data-missing']).toBe('v2_workstreams')
    expect(normText(tree)).toContain('The Factonio rail needs a newer Factonio backend.')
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

function openBeacon(answers: Answers = beaconAnswers()) {
  serve(answers)
  const m = mountArea('status-pill')
  fire(find(m.render(), hasCls('fc2-beacon')))
  return { m, tree: m.render() }
}

describe('Beacon global Inbox popover', () => {
  test('need-you rows, Being handled and Running · N (at most 8) with their deep links', () => {
    const { tree } = openBeacon()
    const pop = get(tree, byAttr('role', 'dialog'))
    expect([beaconBtn(tree).props['aria-expanded'], beaconBtn(tree).props['aria-haspopup']]).toEqual(['true', 'dialog'])
    expect(findAll(pop, n => n.type === 'h2' || n.type === 'h3').map(h => normText(h.node))).toEqual(['2 need you', 'Being handled · nothing needed from you', 'Running · 9'])
    const hrefs = findAll(pop, n => n.type === 'a' && String(n.props['className']).includes('fc2-pop-row')).map(h => h.node.props['href'])
    // K6: a needs-you row opens its Inbox row; a being-handled row opens where it is watched (the Inspector).
    expect(hrefs.slice(0, 3)).toEqual(['/factonio?tab=inbox&item=land%3A1', '/factonio?tab=inbox&item=harness%3Aacme', '/factonio?tab=workstreams&ws=alpha&unit=pr%3A1'])
    expect(hrefs.length).toBe(3 + 8)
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

  test('a row navigates and closes; Escape and an outside pointer close and restore focus to the Beacon', async () => {
    let { m, tree } = openBeacon()
    fire(find(tree, n => n.type === 'a' && normText(n).startsWith('approve_harness')))
    tree = m.render()
    expect([env.navigations, find(tree, byAttr('role', 'dialog'))]).toEqual([['/factonio?tab=inbox&item=harness%3Aacme'], null])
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
    expect(beaconTitle({ need_you_count: 1, running_count: 0, audit_count: 0, preview: null as never })).toBe('1 needs you · nothing running')
    // The popover of an older backend names what is missing instead of probing.
    const { tree } = openBeacon({ status: status(ATT(1), ['v2_inbox']) })
    expect(normText(get(tree, byAttr('role', 'dialog')))).toContain('The global Inbox needs a newer Factonio backend.')
  })
})

// --- ::your-turn ---------------------------------------------------------------------------------------

function renderYourTurn(props: Rec, ctx: Rec = {}) {
  const yt = must(registerPlugin({ ctx }).regs.find(r => r.id === 'your-turn'))
  const hooks = new Hooks()
  const render = () => { env.hooks = hooks; const t = expand((yt.data as { render: (p: unknown) => unknown }).render(props)); hooks.flush(); return t }
  return render
}

describe('::your-turn card', () => {
  test('step, where and command (host clipboard door) plus this session\'s items: needs-you to the Inbox, the rest to the Inspector', async () => {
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
    const items = findAll(get(tree, hasCls('fc2-yt-items')), n => n.type === 'a')
    expect(items.map(h => [normText(h.node), h.node.props['href']])).toEqual([
      ['Ready to land Item land:1 ↗', '/factonio?tab=inbox&item=land%3A1'], ['Approve design Item design:a ↗', '/factonio?tab=inbox&item=design%3Aa'], ['Item fyi:1 ↗', '/factonio?tab=workstreams&ws=alpha&unit=pr%3A1'],
    ])
    serve({ status: status(ATT(0)), [`inbox/session/${S}`]: { ...SESSION_INBOX, items: [] } })
    expect(normText(renderYourTurn({ attrs: { do: 'x' }, sessionId: S })())).toContain('Nothing is waiting on you in this session.')
    // No v2_inbox: the step card still works, without the list.
    serve({ status: status(ATT(0), []) })
    const old = renderYourTurn({ attrs: { do: 'x' }, sessionId: S })()
    expect([find(old, hasCls('fc2-yt-items')), find(old, byAttr('data-action', 'mark-done')) !== null]).toEqual([null, true])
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
