// Rendered sidebar one-click workstream Archive control: trigger visibility, click isolation from
// the workstream toggle, the inline confirmation strip (Cancel / Escape send nothing), the single
// `POST /workstreams/{workstream}/archive` with `{ confirmed: true }`, cache invalidation on success
// and 409, and inline barrier-scrubbed errors. Pure eligibility / error text live in pure/workstreams.test.ts.
import { describe, expect, test } from 'bun:test'
import type { HostNode, Mounted, RestHandler } from './harness'
import { byAttr, deferred, env, find, findAll, fire, get, keydown, makeStorage, mountPane, normText, tick } from './harness'

const DONE_T = 'acme-api-archive-me'
const RUN_T = 'acme-api-still-running'
const CLEAN_T = 'acme-api-all-done'
const CACHES = ['factonio/cards', 'factonio/trail', 'factonio/status']
const base = { provider: 'anthropic', model: 'm', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const mk = (o: Record<string, unknown>): Record<string, unknown> => ({ ...base, ...o })
const pr = { repo: 'acme/api', number: 5, url: 'https://github.com/acme/api/pull/5' }
const CARDS = [
  mk({ id: 't_a1', workstream: DONE_T, phase: 'implement', status: 'done', title: '[implement] a', pr, created_at: 100 }),
  mk({ id: 't_a2', workstream: DONE_T, phase: 'verify-blackbox', status: 'done', verdict: 'reject', title: '[verify-blackbox] a', pr, parents: ['t_a1'], created_at: 110 }),
  mk({ id: 't_a3', workstream: DONE_T, phase: 'implement', status: 'blocked', block_kind: 'capability', block_reason: 'no access', title: '[implement] fix', pr, created_at: 120 }),
  mk({ id: 't_r1', workstream: RUN_T, phase: 'implement', status: 'running', title: '[implement] r', created_at: 200 }),
  mk({ id: 't_r2', workstream: RUN_T, phase: 'define', status: 'done', title: '[define] r', created_at: 150 }),
  mk({ id: 't_u1', workstream: null, phase: 'other', status: 'done', title: 'Loose card', created_at: 90 }),
  mk({ id: 't_c1', workstream: CLEAN_T, phase: 'define', status: 'done', title: '[define] c', created_at: 10 }),
  mk({ id: 't_c2', workstream: CLEAN_T, phase: 'implement', status: 'done', title: '[implement] c', created_at: 20 }),
  // Verified: a Build alone is pre-verify `Queued` and keeps its workstream open.
  mk({ id: 't_c3', workstream: CLEAN_T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] c', parents: ['t_c2'], created_at: 30 }),
]
const withA3Running = () => CARDS.map(c => (c.id === 't_a3' ? { ...c, status: 'running' } : c))
const conflict = () => new Error(`409: ${JSON.stringify({ detail: { refused: true, running_card_ids: ['t_a3'] } })}`)

function setCards(cards: readonly unknown[]): void {
  env.queryData = { cards: { data: { cards }, isLoading: false, isError: false }, trail: { data: { decisions: [] }, isLoading: false, isError: false } }
}

function mount(rest: RestHandler): Mounted {
  setCards(CARDS)
  return mountPane({ focused: 'sess_demo', storage: makeStorage({ 'sidebar.scope': 'all' }), rest })
}

const sec = (tree: unknown, t: string) => find(tree, n => n.type === 'section' && n.props['data-workstream'] === t)
const inSec = (tree: unknown, t: string, action: string) => {
  const s = sec(tree, t)
  return s === null ? null : find(s.node, byAttr('data-action', action))
}
const archBtn = (tree: unknown, t: string) => inSec(tree, t, 'archive-ws')
const strip = (tree: unknown, t: string) => {
  const s = sec(tree, t)
  return s === null ? null : find(s.node, byAttr('data-role', 'archive-ws-confirm'))
}
const stripNode = (tree: unknown, t: string): HostNode => {
  const s = strip(tree, t)
  if (s === null) throw new Error(`no archive strip for ${t}`)
  return s.node
}
const stripBtn = (tree: unknown, t: string, action: string) => find(stripNode(tree, t), byAttr('data-action', action))
const toggleExpanded = (tree: unknown, t: string) => get(sec(tree, t)?.node, byAttr('data-action', 'toggle-ws'), 'toggle-ws').props['aria-expanded']

function readBtn(st: HostNode, action: string) {
  const b = get(st, byAttr('data-action', action), action)
  return { text: normText(b), disabled: b.props['disabled'] === true, cls: b.props['className'] }
}

/** The open confirmation strip of workstream `t`; a closed strip fails the test. */
function readStrip(tree: unknown, t: string) {
  const st = stripNode(tree, t)
  return {
    text: normText(st), busy: st.props['aria-busy'] ?? null, id: st.props['id'],
    confirm: readBtn(st, 'archive-ws-confirm'), cancel: readBtn(st, 'archive-ws-cancel'),
    banners: findAll(st, n => n.props['className'] === 'fc-banner').map(h => ({ tone: h.node.props['data-tone'], role: h.node.props['role'], text: normText(h.node) })),
  }
}

const alert = (needle: string) => [expect.objectContaining({ role: 'alert', text: expect.stringContaining(needle) })]

function headKids(tree: unknown, t: string): unknown[] {
  const kids = sec(tree, t)?.node.props['children']
  return (Array.isArray(kids) ? kids : [kids]).filter(Boolean).map(c => (c as HostNode).props['data-role'] ?? (c as HostNode).props['className'])
}

const sections = (tree: unknown) => findAll(tree, n => n.type === 'section').map(h => h.node.props['data-workstream'])
const messages = () => env.notifications.map(n => (n as { message: string }).message)

async function confirmAndSettle(m: Mounted, t: string): Promise<unknown> {
  let tree = m.render()
  fire(archBtn(tree, t))
  tree = m.render()
  const p = fire(stripBtn(tree, t, 'archive-ws-confirm'))
  await Promise.all(p.results)
  await tick()
  return m.render()
}

describe('archive trigger', () => {
  test('only non-running named workstreams (collapsed or expanded) get the trigger', () => {
    const m = mount(async () => ({ ok: true }))
    const tree = m.render()
    const b = archBtn(tree, DONE_T)
    expect(sections(tree)).toContain('')
    expect(b).not.toBeNull()
    expect(archBtn(tree, CLEAN_T)).not.toBeNull()
    expect(toggleExpanded(tree, CLEAN_T)).toBe('false')
    expect(archBtn(tree, RUN_T)).toBeNull()
    expect(archBtn(tree, '')).toBeNull()
    const p = b?.node.props ?? {}
    expect({ label: p['aria-label'], title: p['title'], expanded: p['aria-expanded'], cls: p['className'], type: p['type'] })
      .toEqual({ label: 'Archive workstream', title: 'Archive workstream', expanded: 'false', cls: 'fc-sb-iconbtn fc-sb-ws-archive', type: 'button' })
    expect(find(b?.node, n => n.type === 'svg')).not.toBeNull()
    expect(b?.anc.some(a => a.props['className'] === 'fc-sb-ws-head')).toBe(true)
    expect(m.posts()).toEqual([])
  })

  test('the trigger stops propagation and opens the inline strip below the head', () => {
    const m = mount(async () => ({ ok: true }))
    let tree = m.render()
    const before = toggleExpanded(tree, DONE_T)
    const clicked = fire(archBtn(tree, DONE_T))
    tree = m.render()
    expect(clicked.stopped).toBe(true)
    expect(toggleExpanded(tree, DONE_T)).toBe(before)
    const s = readStrip(tree, DONE_T)
    expect(s.text).toContain('Archive workstream?')
    expect(s.text).toContain('3 cards')
    expect(s.confirm).toEqual({ text: 'Archive', disabled: false, cls: 'fc-sb-btn fc-sb-btn--warn' })
    expect(s.cancel.text).toBe('Cancel')
    expect(s.banners).toEqual([])
    const trigger = archBtn(tree, DONE_T)?.node.props ?? {}
    expect(trigger['aria-expanded']).toBe('true')
    expect(trigger['aria-controls']).toBe(s.id)
    expect(headKids(tree, DONE_T).slice(0, 2)).toEqual(['fc-sb-ws-head', 'archive-ws-confirm'])
    expect(m.focusLog).toEqual(['Cancel'])
    expect(findAll(tree, byAttr('data-role', 'archive-ws-confirm')).length).toBe(1)
  })

  test('Cancel, Escape and re-toggling close the strip and send nothing', () => {
    const m = mount(async () => ({ ok: true }))
    let tree = m.render()
    fire(archBtn(tree, DONE_T))
    tree = m.render()
    const cancel = fire(stripBtn(tree, DONE_T, 'archive-ws-cancel'))
    tree = m.render()
    expect(cancel.stopped).toBe(true)
    expect(strip(tree, DONE_T)).toBeNull()
    expect(m.focusLog.slice(-1)).toEqual(['Archive workstream'])

    fire(archBtn(tree, DONE_T))
    tree = m.render()
    expect(keydown(stripNode(tree, DONE_T), 'Enter')).toEqual({ stopped: false, prevented: false })
    tree = m.render()
    expect(strip(tree, DONE_T)).not.toBeNull()
    expect(keydown(stripNode(tree, DONE_T), 'Escape')).toEqual({ stopped: true, prevented: true })
    tree = m.render()
    expect(strip(tree, DONE_T)).toBeNull()

    fire(archBtn(tree, DONE_T))
    tree = m.render()
    fire(archBtn(tree, DONE_T))
    tree = m.render()
    expect(strip(tree, DONE_T)).toBeNull()
    expect(m.posts()).toEqual([])
  })

  test('a collapsed workstream opens the strip without expanding', () => {
    const m = mount(async () => ({ ok: true }))
    let tree = m.render()
    fire(archBtn(tree, CLEAN_T))
    tree = m.render()
    expect(readStrip(tree, CLEAN_T).text).toContain('3 cards')
    expect(toggleExpanded(tree, CLEAN_T)).toBe('false')
  })
})

describe('archive request', () => {
  test('Confirm posts once and success removes the workstream until a new card arrives', async () => {
    const d = deferred<unknown>()
    const m = mount(() => d.promise)
    let tree = m.render()
    fire(archBtn(tree, DONE_T))
    tree = m.render()
    const p = fire(stripBtn(tree, DONE_T, 'archive-ws-confirm'))
    tree = m.render()
    const busy = readStrip(tree, DONE_T)
    expect(p.stopped).toBe(true)
    expect(busy.busy).toBe('true')
    expect(busy.confirm).toMatchObject({ text: 'Archiving…', disabled: true })
    expect(busy.cancel.disabled).toBe(true)
    fire(stripBtn(tree, DONE_T, 'archive-ws-confirm'))
    expect(m.posts().length).toBe(1)

    d.resolve({ ok: true, archived: true, workstream: DONE_T, archived_count: 3 })
    await Promise.all(p.results)
    await tick()
    tree = m.render()
    expect(m.posts()).toEqual([{ path: `/workstreams/${DONE_T}/archive`, opts: { method: 'POST', body: { confirmed: true } } }])
    for (const k of CACHES) expect(m.client.invalidated).toContain(k)
    expect(sec(tree, DONE_T)).toBeNull()
    expect(sections(tree)).toContain(RUN_T)
    expect(messages()).toEqual(['Workstream archived'])

    setCards([...CARDS, mk({ id: 't_a9', workstream: DONE_T, phase: 'define', status: 'todo', title: '[define] new', created_at: 300 })])
    expect(sec(m.render(), DONE_T)).not.toBeNull()
  })

  test('a 409 keeps the workstream, refreshes live state and shows an inline alert', async () => {
    const m = mount(async () => { throw new Error(`409: ${JSON.stringify({ detail: { ok: false, archived: false, refused: true, running_card_ids: ['t_a3'], error: 'workstream has running cards' } })}`) })
    const tree = await confirmAndSettle(m, DONE_T)
    expect(sec(tree, DONE_T)).not.toBeNull()
    expect(m.posts().length).toBe(1)
    for (const k of CACHES) expect(m.client.invalidated).toContain(k)
    const st = readStrip(tree, DONE_T)
    expect(st.busy).toBeNull()
    expect(st.confirm.disabled).toBe(false)
    expect(st.cancel.disabled).toBe(false)
    expect(st.banners).toEqual(alert('started running'))
    expect(st.banners[0]).toMatchObject({ tone: 'bad' })
    expect(env.notifications).toEqual([])
  })

  test('other failures show an inline, barrier-scrubbed error without invalidating', async () => {
    const cases: [Error, string][] = [
      [new Error('422: {"detail":"see holdout/s2.md for the reason"}'), '422:'],
      [new Error('503: {"detail":"kanban.db is unreadable"}'), '503: kanban.db is unreadable'],
      [new TypeError('Failed to fetch'), 'Network error'],
    ]
    for (const [err, needle] of cases) {
      const m = mount(async () => { throw err })
      const tree = await confirmAndSettle(m, DONE_T)
      const st = readStrip(tree, DONE_T)
      expect(sec(tree, DONE_T)).not.toBeNull()
      expect(m.client.invalidated).toEqual([])
      expect(st.confirm.disabled).toBe(false)
      expect(st.banners).toMatchObject([{ text: expect.stringContaining(needle) }])
      expect(st.text.toLowerCase()).not.toContain('holdout')
    }
  })

  test('a 409 error survives the running-card refetch until dismissed', async () => {
    const m = mount(async () => { throw conflict() })
    let tree = await confirmAndSettle(m, DONE_T)
    setCards(withA3Running())
    m.render()
    tree = m.render()
    const after = readStrip(tree, DONE_T)
    expect(after.banners).toEqual(alert('started running'))
    expect(after.confirm.disabled).toBe(true)
    expect(after.cancel.disabled).toBe(false)
    expect(archBtn(tree, DONE_T)).toBeNull()

    fire(stripBtn(tree, DONE_T, 'archive-ws-confirm'))
    await tick()
    tree = m.render()
    expect(m.posts().length).toBe(1)
    fire(stripBtn(tree, DONE_T, 'archive-ws-cancel'))
    tree = m.render()
    expect({ strip: strip(tree, DONE_T) !== null, visible: sec(tree, DONE_T) !== null, trigger: archBtn(tree, DONE_T) !== null })
      .toEqual({ strip: false, visible: true, trigger: false })

    // An untried confirmation simply closes when a card starts running.
    setCards(CARDS)
    tree = m.render()
    fire(archBtn(tree, DONE_T))
    tree = m.render()
    expect(strip(tree, DONE_T)).not.toBeNull()
    setCards(withA3Running())
    m.render()
    tree = m.render()
    expect(strip(tree, DONE_T)).toBeNull()
    expect(m.posts().length).toBe(1)
  })

  test('a pending archive cannot be dismissed, re-toggled or re-posted', async () => {
    const d = deferred<unknown>()
    const m = mount(() => d.promise)
    let tree = m.render()
    fire(archBtn(tree, DONE_T))
    tree = m.render()
    const p = fire(stripBtn(tree, DONE_T, 'archive-ws-confirm'))
    tree = m.render()
    const trig = get(sec(tree, DONE_T)?.node, byAttr('data-action', 'archive-ws'), 'archive trigger').props
    expect({ disabled: trig['disabled'], expanded: trig['aria-expanded'] }).toEqual({ disabled: true, expanded: 'true' })

    const extra: unknown[] = []
    const attempts: [string, () => void][] = [
      ['header', () => { const b = archBtn(tree, DONE_T); if (b) extra.push(...fire(b).results) }],
      ['header-again', () => { const b = archBtn(tree, DONE_T); if (b) extra.push(...fire(b).results) }],
      ['escape', () => { if (strip(tree, DONE_T)) keydown(stripNode(tree, DONE_T), 'Escape') }],
      ['cancel', () => { const b = strip(tree, DONE_T) && stripBtn(tree, DONE_T, 'archive-ws-cancel'); if (b) extra.push(...fire(b).results) }],
      ['confirm-again', () => { const b = strip(tree, DONE_T) && stripBtn(tree, DONE_T, 'archive-ws-confirm'); if (b) extra.push(...fire(b).results) }],
    ]
    for (const [label, attempt] of attempts) {
      attempt()
      tree = m.render()
      expect({ label, busy: readStrip(tree, DONE_T).busy, posts: m.posts().length }).toEqual({ label, busy: 'true', posts: 1 })
    }

    d.reject(conflict())
    await Promise.all([...p.results, ...extra].map(x => Promise.resolve(x).catch(() => null)))
    await tick()
    tree = m.render()
    const settled = readStrip(tree, DONE_T)
    expect(settled.busy).toBeNull()
    expect(settled.banners).toEqual(alert('started running'))
    expect(settled.cancel.disabled).toBe(false)
    expect(get(sec(tree, DONE_T)?.node, byAttr('data-action', 'archive-ws'), 'archive trigger').props['disabled']).not.toBe(true)
    expect(m.posts().length).toBe(1)
    expect(env.notifications).toEqual([])
  })
})
