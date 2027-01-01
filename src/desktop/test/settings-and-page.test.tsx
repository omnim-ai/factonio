// Settings → Plugins → Factonio registration, the /factonio page shell (Work · Ledger · Insights · Resources · Settings, landing on
// Work), the status-bar Beacon and the `::your-turn` Mark Done flow.
import { afterEach, beforeEach, describe, expect, spyOn, test } from 'bun:test'
import type { PluginContribution, UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryAnswer, QueryResult } from './harness'
import { Hooks, atLocation, byAttr, env, expand, find, findAll, fire, get, hasCls, keydown, mountArea, mountPage, must, normText, patchHost, registerPlugin, setLocation, tick } from './harness'
import { STYLES } from '../styles/styles'

type Rec = Record<string, unknown>
type Opts = UseQueryOptions<unknown>

// --- fixtures ----------------------------------------------------------------------------------

const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

/** `GET /status` of a backend serving the /v2 Insights and Ledger (every other /v2 query stays loading). */
const V2_PAGE_STATUS = { capabilities: ['v2_insights', 'v2_trail'], attention: null }
const v2Page: QueryAnswer = (o: Opts) => (o.queryKey[2] === 'status' ? ok(V2_PAGE_STATUS) : LOADING)

/** Page queries: only the /v2 status (every other /v2 query stays loading). */
function pageEnv(): void {
  env.queryData = { v2: v2Page }
}

// --- readers -----------------------------------------------------------------------------------

const cls = (n: unknown): string => String((n as HostNode).props['className'] ?? '')
const kids = (n: HostNode): HostNode[] => [n.props['children']].flat(2).filter((c): c is HostNode => typeof c === 'object' && c !== null)
const activeTab = (tree: unknown): unknown => find(tree, byAttr('role', 'tabpanel'))?.node.props['data-tab'] ?? null

const tabsOf = (tree: unknown) => findAll(get(tree, byAttr('role', 'tablist')), byAttr('role', 'tab')).map(h => ({
  tab: h.node.props['data-tab'], selected: h.node.props['aria-selected'], tabIndex: h.node.props['tabIndex'],
  controls: h.node.props['aria-controls'], id: h.node.props['id'], text: normText(h.node),
}))
const panelsOf = (tree: unknown) => findAll(tree, byAttr('role', 'tabpanel')).map(h => ({ tab: h.node.props['data-tab'], id: h.node.props['id'], labelledBy: h.node.props['aria-labelledby'] }))
const hasTrail = (tree: unknown) => find(tree, hasCls('fc2-led')) !== null
const hasRepos = (tree: unknown) => find(tree, hasCls('fc2-repos-tab')) !== null

// --- mounts ------------------------------------------------------------------------------------

/** Move to `hash`, then render a page mount twice so effects settle. */
const renderAt = (m: Mounted, hash: string): unknown => atLocation(hash, () => { m.render(); return m.render() })

beforeEach(() => {
  env.navigations.length = 0
  env.notifications.length = 0
})
afterEach(() => {
  env.queryData = {}
  env.navigations.length = 0
  env.notifications.length = 0
})

// --- registration ------------------------------------------------------------------------------

describe('plugin registration', () => {
  test('registers one Settings page and every contribution on a modern host', () => {
    const pages: PluginContribution[] = []
    const items: PluginContribution[] = []
    registerPlugin({ ctx: { registerMany: (xs: PluginContribution[]) => { items.push(...xs) }, registerSettingsPage: (p: PluginContribution) => { pages.push(p) } } })
    expect(pages).toHaveLength(1)
    const page = must(pages[0])
    expect([page.id, page.title, (page as unknown as Rec)['icon'], typeof page.render]).toEqual(['settings', 'Factonio', 'circuit-board', 'function'])
    // No manual Agent settings duplicate: the host folds config_schema underneath.
    expect(Object.keys(page)).not.toContain('children')
    const ids = items.map(r => r.id)
    for (const id of ['page', 'nav', 'open', 'pane', 'status-pill', 'your-turn']) expect(ids).toContain(id)
  })

  test('an older host without registerSettingsPage still registers the page', () => {
    let regs: PluginContribution[] = []
    expect(() => { regs = registerPlugin({ ctx: { registerSettingsPage: undefined } }).regs }).not.toThrow()
    const ids = regs.map(r => r.id)
    expect(ids).toContain('page')
    expect(ids).not.toContain('settings')
  })

})

// --- /factonio page shell ---------------------------------------------------------------------

const ORDER = [['work', 'Work'], ['ledger', 'Ledger'], ['insights', 'Insights'], ['resources', 'Resources'], ['settings', 'Settings']]

describe('/factonio page shell', () => {
  test('APG tabs in order, landing on Work; only the active panel mounts or fetches', () => {
    pageEnv()
    const m = mountArea('page')
    const o = renderAt(m, '#/factonio')
    const head = get(o, n => n.type === 'header' && hasCls('fc2-page-head')(n))
    expect(find(head, byAttr('role', 'tablist'))?.node.props['aria-label']).toBe('Factonio')
    expect(normText(get(head, n => n.type === 'h1'))).toBe('Factonio')
    expect(normText(get(head, hasCls('fc2-sub')))).toBe('Every chat and repository: act, audit, measure, tune.')
    expect(tabsOf(o).map(x => [x.tab, x.text])).toEqual(ORDER)
    expect(tabsOf(o).map(x => [x.selected, x.tabIndex, x.controls, x.id])).toEqual([
      ['true', 0, 'fc2-panel-work', 'fc2-tab-work'],
      ['false', -1, 'fc2-panel-ledger', 'fc2-tab-ledger'],
      ['false', -1, 'fc2-panel-insights', 'fc2-tab-insights'],
      ['false', -1, 'fc2-panel-resources', 'fc2-tab-resources'],
      ['false', -1, 'fc2-panel-settings', 'fc2-tab-settings'],
    ])
    expect(panelsOf(o)).toEqual([{ tab: 'work', id: 'fc2-panel-work', labelledBy: 'fc2-tab-work' }])
    // Inactive panels never mount or fetch.
    expect([hasTrail(o), hasRepos(o), env.queries.some(q => q.key[1] === 'v2' && q.key[2] === 'trail')]).toEqual([false, false, false])
    // Header, then the single active panel; the shell itself makes no request.
    const wrap = get(o, hasCls('fc2-wrap'))
    expect(kids(wrap).map(c => c.props['role'] ?? cls(c))).toEqual(['fc2-page-head', 'tabpanel'])
    expect(m.rests).toEqual([])
    const settings = mountPage('settings').render()
    expect([panelsOf(settings).map(x => x.tab), hasRepos(settings), hasTrail(settings)]).toEqual([['settings'], true, false])
    const ledger = mountPage('ledger').render()
    expect([panelsOf(ledger).map(x => x.tab), hasTrail(ledger), hasRepos(ledger)]).toEqual([['ledger'], true, false])
  })

  test('canonical, legacy and workstream deep links resolve; unknown tabs land on the first visible tab (Work)', () => {
    pageEnv()
    const cases: [string, string][] = [
      ['#/factonio', 'work'], ['#/factonio?tab=insights', 'insights'], ['#/factonio?tab=resources', 'resources'], ['#/factonio?tab=ledger', 'ledger'], ['#/factonio?tab=settings', 'settings'],
      ['#/factonio?tab=repos', 'settings'], ['#/factonio?tab=repos&section=policy', 'settings'],
      ['#/factonio?tab=overview', 'insights'], ['#/factonio?tab=decisions', 'ledger'], ['#/factonio?tab=repositories', 'settings'],
      ['#/factonio?tab=%20Repositories%20', 'settings'], ['#/factonio?workstream=acme-api-i42', 'ledger'], ['#/factonio?tenant=acme-api-i42', 'ledger'],
      ['#/factonio?tab=repos&workstream=acme', 'settings'], ['#/factonio?tab=work', 'work'], ['#/factonio?tab=workstreams&workstream=acme', 'work'],
      ['#/factonio?tab=inbox&item=x', 'work'], ['#/factonio?tab=Workstreams&ws=w&unit=u&stage=build', 'work'],
      ['#/factonio?tab=bogus', 'work'], ['#/factonio?workstream=%20%20', 'work'],
    ]
    for (const [hash, want] of cases) expect([hash, activeTab(renderAt(mountArea('page'), hash))]).toEqual([hash, want])
  })

  test('route reactivity: a hash change, Back or Forward re-renders the page from the new route; unmount stops listening', () => {
    pageEnv()
    const m = mountPage('insights')
    expect(activeTab(m.render())).toBe('insights')
    setLocation('#/factonio?tab=ledger')
    expect(activeTab(m.renderDirty())).toBe('ledger')
    Object.defineProperty(globalThis, 'location', { value: { hash: '#/factonio?tab=settings', search: '' }, configurable: true, writable: true })
    globalThis.dispatchEvent(new Event('popstate'))
    expect(activeTab(m.renderDirty())).toBe('settings')
    // An unrelated re-render never re-applies an older route.
    expect(activeTab(m.render())).toBe('settings')
    const before = m.renderCounts.get('FactonioPage')
    m.unmount()
    setLocation('#/factonio?tab=work')
    expect(m.renderCounts.get('FactonioPage')).toBe(before)
  })

  test('keyboard: arrows wrap over visible tabs, Home/End jump, selection follows focus and writes the route', () => {
    pageEnv()
    const m = mountPage('resources')
    let tree = m.render()
    m.focusLog.length = 0
    env.navigations.length = 0
    const press = (key: string) => {
      const r = keydown(get(tree, byAttr('role', 'tablist')), key)
      tree = m.render()
      return [activeTab(tree), r.prevented]
    }
    const keys = ['ArrowRight', 'ArrowRight', 'ArrowRight', 'ArrowLeft', 'Home', 'End', 'a'].map(press)
    expect(keys).toEqual([
      ['settings', true], ['work', true], ['ledger', true], ['work', true], ['work', true], ['settings', true], ['settings', false],
    ])
    expect(m.focusLog).toEqual(['fc2-tab-settings', 'fc2-tab-work', 'fc2-tab-ledger', 'fc2-tab-work', 'fc2-tab-work', 'fc2-tab-settings'])
    expect(env.navigations).toEqual(['settings', 'work', 'ledger', 'work', 'work', 'settings'].map(t => `/factonio?tab=${t}`))
    fire(find(tree, byAttr('data-tab', 'ledger')))
    expect([activeTab(m.render()), env.navigations.at(-1)]).toEqual(['ledger', '/factonio?tab=ledger'])
  })

})

// --- status-bar Beacon ---------------------------------------------------------------------------

const CAPS = ['v2_inbox', 'v2_refresh', 'v2_workstreams']
const preview = (n: number) => Array.from({ length: n }, (_, i) => ({ kind: 'land_change', title: `Item ${i + 1}` }))
const attention = (need: number, running: number, previews = 0) => ({ need_you_count: need, running_count: running, preview: preview(previews) })
const statusOf = (att: unknown, caps: string[] = CAPS) => ({ ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: caps, attention: att })
const answerStatus = (r: QueryResult) => { env.queryData = { v2: (o: Opts) => (o.queryKey[2] === 'status' ? r : LOADING) } }

function readBeacon(tree: unknown) {
  const b = get(tree, hasCls('fc2-beacon'), 'beacon')
  return { state: b.props['data-state'], text: normText(b), title: String(b.props['title']), live: normText(get(tree, byAttr('aria-live', 'polite'))) }
}

describe('status-bar Beacon', () => {
  test('the page and Beacon show the served incomplete totals warning instead of an all-clear', () => {
    const warning = 'Totals are incomplete. Cannot read the river Workstream.'
    answerStatus(ok({ ...statusOf(attention(0, 0)), warning }))
    expect(readBeacon(mountArea('status-pill').render()).title).toBe(warning)
    expect(normText(mountPage('work').render())).toContain(warning)
  })

  test('reads GET /status.attention: need-you and running copy', () => {
    const copy = (need: number, running: number) => {
      answerStatus(ok(statusOf(attention(need, running))))
      return readBeacon(mountArea('status-pill').render()).text
    }
    expect([copy(2, 1), copy(1, 0), copy(0, 3), copy(0, 0)]).toEqual([
      '2 need you · 1 running', '1 needs you · nothing running', 'Nothing needs you · 3 running', 'Nothing needs you · nothing running',
    ])
    const seen: Opts[] = []
    env.queryData = { v2: (o: Opts) => { seen.push(o); return ok(statusOf(attention(0, 0))) } }
    mountArea('status-pill').render()
    // No v2_events: no feed, so /status falls back to a 60 s refetch (never faster).
    expect(seen.map(o => [o.queryKey, o.refetchInterval])).toContainEqual([['factonio', 'v2', 'status'], 60000])
  })

  test('the tooltip lists at most 5 served preview titles; shape glyphs mark need-you and running', () => {
    answerStatus(ok(statusOf(attention(7, 2, 7))))
    const tree = mountArea('status-pill').render()
    expect(readBeacon(tree).title.split('\n')).toEqual(['7 need you · 2 running', ...[1, 2, 3, 4, 5].map(i => `• Item ${i}`)])
    expect(findAll(get(tree, hasCls('fc2-beacon')), n => n.type === 'svg').map(h => h.node.props['data-glyph'])).toEqual(['dia', 'running'])
    expect(['role', 'aria-label', 'aria-hidden'].map(k => get(tree, byAttr('data-glyph', 'running')).props[k])).toEqual(['img', 'Running', undefined])
    answerStatus(ok(statusOf(attention(0, 0))))
    expect(findAll(get(mountArea('status-pill').render(), hasCls('fc2-beacon')), n => n.type === 'svg')).toEqual([])
  })

  test('a polite live region announces count changes, never the first load', () => {
    let att = attention(1, 1)
    env.queryData = { v2: (o: Opts) => (o.queryKey[2] === 'status' ? ok(statusOf(att)) : LOADING) }
    const m = mountArea('status-pill')
    m.render()
    expect(readBeacon(m.render()).live).toBe('')
    att = attention(2, 1)
    m.render()
    expect(readBeacon(m.render()).live).toBe('2 need you · 1 running')
  })

  test('loading, failed, stale, unavailable and older-backend states; a 24px target that opens the global inbox', () => {
    answerStatus(LOADING)
    expect(readBeacon(mountArea('status-pill').render()).state).toBe('loading')
    answerStatus({ data: undefined, isLoading: false, isError: true, error: new Error('503: {"detail":{"code":"store_unavailable","message":"kanban.db is unreadable."}}') } as QueryResult)
    const failed = readBeacon(mountArea('status-pill').render())
    expect([failed.state, failed.text, failed.title]).toEqual(['error', 'Factonio unavailable', 'Factonio status unavailable: kanban.db is unreadable.'])
    answerStatus({ data: statusOf(attention(1, 0)), isLoading: false, isError: true, error: new TypeError('Failed to fetch') } as QueryResult)
    const stale = readBeacon(mountArea('status-pill').render())
    expect([stale.state, stale.text]).toEqual(['stale', '1 needs you · nothing running'])
    for (const old of [statusOf(null, ['v2_refresh']), statusOf(attention(1, 0), ['v2_refresh'])]) {
      answerStatus(ok(old))
      const b = readBeacon(mountArea('status-pill').render())
      expect([b.state, b.title]).toEqual(['unsupported', 'The Beacon needs a newer Factonio backend.'])
    }
    // `v2_inbox` advertised but no summary: the store is unreadable for now, not an older backend.
    answerStatus(ok(statusOf(null)))
    const gone = readBeacon(mountArea('status-pill').render())
    expect([gone.state, gone.title]).toEqual(['unavailable', 'Factonio counts are temporarily unavailable; retrying.'])
    expect(STYLES).toMatch(/\.fc2-beacon \{[^}]*min-height: 24px/)
    const reveals: unknown[] = []
    const restore = patchHost({ revealPane: (id: unknown) => { reveals.push(id) } })
    const m = mountArea('status-pill')
    try { fire(find(m.render(), hasCls('fc2-beacon'))) } finally { restore() }
    expect([reveals, get(m.render(), hasCls('fc2-beacon')).props['aria-expanded']]).toEqual([[], 'true'])
  })

  test('keeps asking for the global refresh every 60 s while visible: a need can come back without a new visit', async () => {
    const ticks: [() => void, number | undefined][] = []
    const interval = spyOn(globalThis, 'setInterval').mockImplementation(((fn: () => void, ms?: number) => { ticks.push([fn, ms]); return 0 }) as unknown as typeof setInterval)
    const clock = spyOn(Date, 'now').mockReturnValue(1_000_000)
    try {
      answerStatus(ok(statusOf(attention(0, 0))))
      const m = mountArea('status-pill', { rest: () => ({ summaries_kicked: false, gate_refresh_kicked: false }) })
      m.render()
      const [tickOnce] = ticks.filter(([, ms]) => ms === 60_000).map(([fn]) => fn)
      const counts = [1_000_000, 1_059_999, 1_060_000, 1_060_001].map(now => { clock.mockReturnValue(now); tickOnce?.(); return m.posts().length })
      expect(counts).toEqual([1, 1, 2, 2])
      answerStatus(ok(statusOf(attention(1, 0))))
      m.render() // a status update keeps the running interval
      expect(ticks.filter(([, ms]) => ms === 60_000)).toHaveLength(1)
    } finally {
      clock.mockRestore()
      interval.mockRestore()
    }
  })

  test('posts POST /v2/refresh {} once on open, only when v2_refresh is advertised', async () => {
    answerStatus(ok(statusOf(attention(0, 0), ['v2_inbox'])))
    const off = mountArea('status-pill', { rest: () => ({}) })
    off.render()
    off.render()
    answerStatus(ok(statusOf(attention(0, 0))))
    const on = mountArea('status-pill', { rest: () => ({ summaries_kicked: true, gate_refresh_kicked: false }) })
    for (let i = 0; i < 3; i++) on.render()
    await tick()
    expect(off.posts()).toEqual([])
    expect(on.posts()).toEqual([{ path: '/v2/refresh', opts: { method: 'POST', body: {} } }])
  })
})

// --- ::your-turn Mark Done -----------------------------------------------------------------------

type Fn = (...a: unknown[]) => unknown
const MSG = 'Done: Rotate staging signing key.'
const neverSubmit: Fn = () => { throw new Error('Mark Done must not submit on prefill hosts') }
const yes: Fn = async () => true
const no: Fn = async () => false
const noop: Fn = () => undefined

function logged(composer: Record<string, Fn>, log: unknown[][]): Record<string, Fn> {
  return Object.fromEntries(Object.entries(composer).map(([k, fn]) => [k, (...a: unknown[]) => { log.push([k, ...a]); return fn(...a) }]))
}

function withNavigator<T>(clipOk: boolean, clip: string[], fn: () => Promise<T>): Promise<T> {
  const prev = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  const writeText = async (t: string) => { if (!clipOk) throw new Error('denied'); clip.push(t) }
  Object.defineProperty(globalThis, 'navigator', { value: { clipboard: { writeText } }, configurable: true, writable: true })
  return fn().finally(() => {
    if (prev === undefined) Reflect.deleteProperty(globalThis, 'navigator')
    else Object.defineProperty(globalThis, 'navigator', prev)
  })
}

const readMark = (tree: unknown) => {
  const b = get(tree, byAttr('data-action', 'mark-done'))
  return { text: normText(b), disabled: b.props['disabled'] === true, state: b.props['data-state'] }
}

async function clickMarkDone(render: () => unknown) {
  const before = readMark(render())
  const out = fire(find(render(), byAttr('data-action', 'mark-done')))
  const pending = readMark(render())
  await Promise.all(out.results)
  await tick()
  return { before, pending, after: readMark(render()) }
}

async function markDone(composer: Record<string, Fn> | undefined, { clipOk = true, sessionId = 'sess_7' as string | null } = {}) {
  const log: unknown[][] = []
  const clip: string[] = []
  const restore = patchHost({ composer: composer === undefined ? undefined : logged(composer, log) })
  const yt = must(registerPlugin().regs.find(r => r.id === 'your-turn'))
  const renderCard = (yt.data as { render: (p: unknown) => unknown }).render
  const hooks = new Hooks()
  const props = { attrs: { do: 'Rotate staging signing key', where: 'terminal', cmd: 'vault rotate --env staging' }, sessionId }
  const render = () => { env.hooks = hooks; return expand(renderCard(props)) }
  try {
    const states = await withNavigator(clipOk, clip, () => clickMarkDone(render))
    return { ...states, log, clip, notes: [...env.notifications] }
  } finally {
    restore()
  }
}

describe('::your-turn Mark Done', () => {
  const IDLE = { text: 'Mark Done', disabled: false, state: 'idle' }
  const NO_COMPOSER = { kind: 'info', message: 'No chat composer is open; copied the reply. Paste it into the thread.' }

  test('prefills and focuses the composer without submitting', async () => {
    const insert = await markDone({ insertText: yes, setDraft: yes, focus: noop, submit: neverSubmit })
    const setDraft = await markDone({ setDraft: yes, focus: noop, submit: neverSubmit })
    const fallback = await markDone({ insertText: no, setDraft: yes, focus: noop, submit: neverSubmit })
    expect(insert.log).toEqual([['insertText', null, MSG, { mode: 'block' }], ['focus', null]])
    expect(setDraft.log).toEqual([['setDraft', null, MSG], ['focus', null]])
    expect(fallback.log.map(c => c[0])).toEqual(['insertText', 'setDraft', 'focus'])
    for (const r of [insert, setDraft, fallback]) {
      expect([r.before, r.pending.disabled]).toEqual([IDLE, true])
      expect(r.after).toEqual({ text: 'Prefilled', disabled: true, state: 'composer' })
      expect([r.clip, r.notes]).toEqual([[], []])
    }
  })

  test('a prefill host with no mounted composer copies the reply, never submits', async () => {
    const unmounted = await markDone({ insertText: no, setDraft: no, focus: noop, submit: neverSubmit })
    const throws = await markDone({ insertText: async () => { throw new Error('boom') }, focus: noop, submit: neverSubmit })
    for (const r of [unmounted, throws]) {
      expect(r.log.map(c => c[0])).not.toContain('submit')
      expect([r.before, r.pending.disabled]).toEqual([IDLE, true])
      expect(r.after).toEqual({ text: 'Copied', disabled: true, state: 'clipboard' })
      expect([r.clip, r.notes]).toEqual([[MSG], [NO_COMPOSER]])
    }
    const noClip = await markDone({ insertText: no, focus: noop, submit: neverSubmit }, { clipOk: false })
    expect(noClip.log.map(c => c[0])).not.toContain('submit')
    expect([noClip.before, noClip.pending.disabled, noClip.after]).toEqual([IDLE, true, IDLE])
    expect((noClip.notes[0] as Rec | undefined)?.['kind']).toBe('error')
  })

  test('older hosts without prefill submit to the thread', async () => {
    const older = await markDone({ submit: () => true })
    expect(older.log).toEqual([['submit', 'sess_7', MSG]])
    expect(older.after).toEqual({ text: 'Done', disabled: true, state: 'submitted' })
    expect((await markDone({ submit: () => true }, { sessionId: null })).log).toEqual([['submit', null, MSG]])
    const throws = await markDone({ submit: () => { throw new Error('no') } })
    expect(throws.after).toEqual(IDLE)
    expect(throws.notes).toEqual([{ kind: 'error', message: 'Could not send the reply to the chat.' }])
  })
})
