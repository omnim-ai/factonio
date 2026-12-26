// A manual `Refresh gate` belongs to the one Unit whose served detail carries that exact action (its repository's
// endpoint, Change and pinned revision): two repositories' same-number Changes in one Workstream never share it, in
// the rail (expanded or a collapsed summary served without actions) or the Inspector, and an action no longer served
// (another revision) or served by two Units (ambiguous) overlays nothing.
import { describe, expect, test } from 'bun:test'
import type { PluginRestOptions } from '@hermes/plugin-sdk'
import type { Mounted } from './harness'
import { find, fire, mountAreas, normText, setLocation } from './harness'
import type { Rec } from './ciFixture'
import { HEAD, REFRESH_GATE, RUNNING, S, Server, WS, ciClockPerTest, hostCache, inspector, settle, unitOf, unitsOpened, wsOf } from './ciFixture'

const { gateOwners, refreshesGate } = await import('../components/CiEvidence')
const { V2_KEY } = await import('../api/v2')

ciClockPerTest()

const A = 'pr:acme/runner#7'
const B = 'pr:other/runner#7'
const OTHER_HEAD = 'c'.repeat(40)
const endpointOf = (key: string) => (key === A ? REFRESH_GATE.endpoint : '/changes/other-runner/7/refresh-gate')
const refreshOf = (key: string, head: string) => ({ ...REFRESH_GATE, endpoint: endpointOf(key), pins: { expected_head_sha: head, workstream: WS } })

/** Two open #7 Changes of two repositories in `WS`, each detail Unit serving its own pinned `Refresh gate`. Manual
 * POSTs are held until `settle(key)`. */
class TwoRepos {
  readonly heads: Record<string, string> = { [A]: HEAD, [B]: HEAD }
  readonly posts: string[] = []
  private readonly held = new Map<string, () => void>()
  private readonly ci = new Server([])

  private units(detail: boolean): Rec[] {
    return [A, B].map(key => {
      const u = unitOf(RUNNING, false, this.heads[key], key)
      Reflect.deleteProperty(u, 'actions')  // a list summary serves none
      const repo = key === A ? 'acme' : 'other'
      return { ...u, title: `Change of ${repo}`, change: { ...(u['change'] as Rec), url: `https://github.com/${repo}/runner/pull/7` },
        ...(detail ? { actions: [refreshOf(key, this.heads[key] ?? HEAD)] } : {}) }
    })
  }

  rest = (path: string, o?: PluginRestOptions): unknown => {
    if (o?.method === 'POST' && path.endsWith('/refresh-gate')) {
      this.posts.push(path)
      return new Promise(resolve => { this.held.set(path, () => resolve({ ok: true })) })
    }
    if (o?.method !== 'POST' && path.startsWith('/v2/workstreams/')) return { ...wsOf(this.units(true)), arenas: [], actions: [], framing_cards: [], pause: null }
    if (o?.method !== 'POST' && path.startsWith('/v2/workstreams')) return { scope: 'session', next_cursor: null, has_more: false, total_count: 1, counts: {}, workstreams: [wsOf(this.units(false))] }
    return this.ci.rest(path, o)
  }

  settle(key: string): void { this.held.get(endpointOf(key))?.() }
}

/** The rail and the Inspector (showing `shown`) mounted together on one plugin context and host cache. */
async function mountBoth(s: TwoRepos, shown: string) {
  ;(globalThis as Rec)['ResizeObserver'] = class { constructor(private readonly cb: (e: unknown[]) => void) {} observe() { this.cb([{ contentRect: { width: 260 } }]) } disconnect() { /* none */ } }
  const [pane, page] = mountAreas(['pane', 'page'], { focused: S, storage: unitsOpened(A, B), rest: s.rest }) as [Mounted, Mounted]
  hostCache(pane, page)
  setLocation(`#/factonio?tab=work&ws=${WS}&unit=${encodeURIComponent(shown)}&stage=merge_gate`)
  const both = { render: () => [pane.render(), page.render()] } as unknown as Mounted
  await settle(both)
  const row = (key: string) => find(pane.render(), n => n.type === 'li' && n.props['data-unit'] === key)
  const railBadge = (key: string) => {
    const r = row(key)
    const badge = r === null ? null : find(r.node, n => String(n.props['className']).includes('fc2-urow-badge'))
    return badge === null ? null : normText(badge.node)
  }
  /** `[rail A, rail B, Inspector]` badges. */
  const look = async () => { await settle(both); return [railBadge(A), railBadge(B), inspector(page.render()).badge] }
  const fromRail = async (key: string) => {
    const r = () => row(key)?.node ?? null
    const stage = find(r(), n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'merge_gate')
    if (stage?.node.props['aria-expanded'] === 'false') fire(stage)
    await settle(both)
    fire(find(r(), n => n.type === 'button' && n.props['data-action'] === 'run' && normText(n) === 'Refresh gate'))
  }
  const fromInspector = () => fire(find(page.render(), n => n.type === 'button' && n.props['data-action'] === 'run' && normText(n) === 'Refresh gate'))
  const collapseRail = async () => {
    for (const key of [A, B]) {
      const toggle = find(row(key)?.node ?? null, n => n.props['data-action'] === 'toggle-unit')
      if (toggle?.node.props['aria-expanded'] === 'true') fire(toggle)
    }
    await settle(both)
  }
  return { pane, page, both, look, fromRail, fromInspector, collapseRail, open: (key: string) => row(key)?.node.props['data-open'] }
}

const ON = 'Checking \u00b7 Refreshing gate'
const OFF = 'Checking'

describe('CI freshness: manual refresh per repository', () => {
  for (const shown of [A, B]) {
    test(`rail start of A (Inspector on ${shown === A ? 'A' : 'B'}): only A reads Refreshing gate, in both panes, until it settles`, async () => {
      const s = new TwoRepos()
      const m = await mountBoth(s, shown)
      expect(await m.look()).toEqual([OFF, OFF, OFF])
      await m.fromRail(A)
      expect([s.posts, await m.look()]).toEqual([[REFRESH_GATE.endpoint], [ON, OFF, shown === A ? ON : OFF]])
      s.settle(A)
      expect(await m.look()).toEqual([OFF, OFF, OFF])
      m.pane.unmount()
      m.page.unmount()
    })
  }

  test('B\'s own refresh overlays only B; both outstanding overlay each its own Change', async () => {
    const s = new TwoRepos()
    const m = await mountBoth(s, B)
    m.fromInspector()
    expect([s.posts, await m.look()]).toEqual([['/changes/other-runner/7/refresh-gate'], [OFF, ON, ON]])
    await m.fromRail(A)
    expect(await m.look()).toEqual([ON, ON, ON])
    s.settle(B)
    expect(await m.look()).toEqual([ON, OFF, OFF])
    s.settle(A)
    expect(await m.look()).toEqual([OFF, OFF, OFF])
  })

  test('collapsed rail summaries (no actions, no rail detail read) still name the right Change from the Inspector\'s detail', async () => {
    const s = new TwoRepos()
    const m = await mountBoth(s, A)
    await m.collapseRail()
    expect([m.open(A), m.open(B), await m.look()]).toEqual(['false', 'false', [OFF, OFF, OFF]])
    m.fromInspector()
    expect([s.posts.length, await m.look()]).toEqual([1, [ON, OFF, ON]])
    s.settle(A)
    expect(await m.look()).toEqual([OFF, OFF, OFF])
  })

  test('a refresh pinned to a revision the detail no longer serves overlays nothing (same head keeps it)', async () => {
    const s = new TwoRepos()
    const m = await mountBoth(s, A)
    await m.fromRail(A)
    expect(await m.look()).toEqual([ON, OFF, ON])
    m.pane.client.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)
    expect(await m.look()).toEqual([ON, OFF, ON])  // re-served at the same head: still A's request
    s.heads[A] = OTHER_HEAD
    m.pane.client.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)
    expect([s.posts.length, await m.look()]).toEqual([1, [OFF, OFF, OFF]])
    s.settle(A)
    expect(await m.look()).toEqual([OFF, OFF, OFF])
  })
})

describe('CI freshness: refresh ownership', () => {
  const action = (key: string, over: Rec = {}) => ({ ...refreshOf(key, HEAD), ...over }) as never
  const owners = gateOwners([{ key: A, actions: [action(A)] }, { key: B, actions: [action(B), action(B, { kind: 'recheck_panel', endpoint: '/panels/evaluate' })] }] as never)

  test('a refresh matches only the Unit serving that exact action in that Workstream', () => {
    const at = (a: Rec, ws = WS, key = A) => refreshesGate([a] as never, owners, ws, key)
    expect([at(action(A)), at(action(B)), at(action(A), WS, B), at(action(B), WS, B), at(action(A), 'ws-other'),
      at(action(A, { pins: { expected_head_sha: HEAD, workstream: null } })), at(action(A, { pins: { expected_head_sha: OTHER_HEAD, workstream: WS } })),
      at(action(A, { kind: 'recheck_panel' })), at(action(A, { endpoint: '/changes/acme-runner/8/refresh-gate' }))])
      .toEqual([true, false, false, true, false, false, false, false, false])
    expect([refreshesGate([action(A)], undefined, WS, A), refreshesGate([], owners, WS, A)]).toEqual([false, false])
  })

  test('an action two Units serve is ambiguous: it names neither', () => {
    const both = gateOwners([{ key: A, actions: [action(A)] }, { key: B, actions: [action(A)] }] as never)
    expect([both.get(REFRESH_GATE.endpoint), refreshesGate([action(A)], both, WS, A), refreshesGate([action(A)], both, WS, B)]).toEqual([undefined, false, false])
    expect([...both.values()]).toEqual([null])
  })

  test('a payload without units or actions (an older or partial detail) serves no refresh', () => {
    expect([gateOwners(null as never).size, gateOwners([{ key: A }, { key: B, actions: null }, { key: B, actions: [null] }] as never).size]).toEqual([0, 0])
  })
})
