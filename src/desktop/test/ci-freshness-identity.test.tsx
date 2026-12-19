// CI freshness identity: a rejected request qualifies the observations it was about, by identity (Unit, Change,
// revision, observation), never by a shared deadline; an acknowledgement (a no-op or a kick) is not an observation;
// an unknown freshness contract is unconfirmed and drives no request; historical gate facts name the head they
// observed. Each case runs in the rail and the Inspector on the shared fixture.
import { describe, expect, jest, test } from 'bun:test'
import type { PluginContext, PluginRestOptions, QueryClient } from '@hermes/plugin-sdk'
import type { Mounted } from './harness'
import { find, fire, makeStorage, mountAreas, normText, setLocation } from './harness'
import type { Phase, Rec } from './ciFixture'
import { HEAD, RUNNING, S, STATUS, Server, T0, WS, ciClockPerTest, flush, hostCache, inspector, mountInspector, mountRail, passing, rail, scoped, settle, unitOf, until } from './ciFixture'

const { CiSchedule, evidenceOf } = await import('../api/ciRefresh')
const { ciView, compactWord, utcStamp } = await import('../components/CiEvidence')

ciClockPerTest()

const OTHER = 'b'.repeat(40)
const NOOP = { summaries_kicked: false, gate_refresh_kicked: false }
const KICK = { summaries_kicked: true, gate_refresh_kicked: true }
const DEADLINE = T0 + 25_000
/** Snapshot A (observed on `HEAD`) read after the Unit moved to `OTHER`: outdated, the same deadline as `RUNNING`. */
const OUTDATED: Phase = { ...RUNNING, freshness: { state: 'outdated', last_ok_ms: T0, refresh_at_ms: DEADLINE }, observed: HEAD }
/** A settled pass observed 155 s before `RUNNING`'s pending one: another observation with the very same deadline. */
const OLDER_PASS: Phase = { ...RUNNING, freshness: { state: 'fresh', last_ok_ms: T0 - 155_000, refresh_at_ms: DEADLINE }, ci: 'pass', cell: ['ok', 'Passed'] }

type Pane = 'rail' | 'inspector'
const PANES: readonly Pane[] = ['rail', 'inspector']
interface Seen { badge: string | null; note: string | null; time: string | null; facts: string | null }

/** Mount one pane alone; the rail opens its Merge Gate detail (closed while running). `look` reads it. */
async function mount(pane: Pane, s: Server): Promise<{ m: Mounted; look: (tree?: unknown) => Seen }> {
  if (pane === 'inspector') {
    const m = mountInspector(s)
    await settle(m)
    return { m, look: tree => inspector(tree ?? m.render()) }
  }
  const m = mountRail(s)
  await settle(m)
  const look = (tree?: unknown): Seen => {
    const r = rail(tree ?? m.render())
    if (r.gateOpen === 'false') fire(find(m.render(), n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'merge_gate'))
    return r.gateOpen === 'false' ? rail(m.render()) : r
  }
  look()
  return { m, look }
}
const words = (v: Seen) => [v.badge, v.note, v.time]
const FAILED = ['CI refresh failed', 'Could not refresh.', `Last checked ${utcStamp(T0, false)}`]

describe('CI freshness identity', () => {
  for (const pane of PANES) {
    test(`${pane}: after a rejected request, no-op and kick acknowledgements keep the failure and last success until a valid observation supersedes it`, async () => {
      const s = new Server([])
      s.replies = ['reject', NOOP, KICK]
      const { m, look } = await mount(pane, s)
      const due = () => scoped(s).filter(p => p.at >= DEADLINE).map(p => p.at - T0)
      await until(m, 61_000)
      expect([due().length, words(look())]).toEqual([1, FAILED])
      await until(m, 121_000)
      expect([due().length, words(look())]).toEqual([2, FAILED])  // 202 false/false: requesting ends, failure stays
      await until(m, 181_000)
      expect([due().length, words(look())]).toEqual([3, FAILED])  // a true kick is an acknowledgement, not evidence
      s.phase = passing(T0 + 182_000)  // a valid newer observation persists; the next re-read shows it
      expect(words(look(await until(m, 200_000)))).toEqual(['Held', null, `Last checked ${utcStamp(T0 + 182_000, false)}`])
    })

    test(`${pane}: a late rejection about revision A never qualifies revision B's outdated evidence sharing its deadline; B names the head A observed`, async () => {
      const s = new Server([])
      let fail: () => void = () => undefined
      s.hold = (_ok, rejectIt) => { fail = rejectIt }
      const { m, look } = await mount(pane, s)
      await until(m, 61_000)
      const sent = scoped(s).filter(p => p.at >= DEADLINE).length
      s.head = OTHER  // the Unit moves to B before any new observation: A's snapshot is outdated, same deadline
      s.phase = OUTDATED
      const checked = `Last checked ${utcStamp(T0, false)}`
      const outdated = ['CI outdated', 'Not valid for this Build or revision.', checked]
      const requesting = ['CI outdated \u00b7 Requesting refresh', 'Requesting Workstream refresh\u2026 Not valid for this Build or revision.', checked]
      expect([sent, words(look(await until(m, 80_000)))]).toEqual([1, requesting])  // B shown while A's request is out
      fail()
      const v = look(await settle(m))
      expect(words(v)).toEqual(outdated)
      expect([v.facts?.includes(`Observed head ${HEAD.slice(0, 7)}`), v.facts?.includes(OTHER.slice(0, 7))]).toEqual([true, false])
    })

    test(`${pane}: unknown or malformed freshness reads CI unconfirmed with qualified history, no time and no scheduled request`, async () => {
      for (const freshness of [{ state: 'future_state', last_ok_ms: T0, refresh_at_ms: DEADLINE }, { state: 'fresh', last_ok_ms: T0, refresh_at_ms: 'soon' }]) {
        jest.setSystemTime(T0)
        const s = new Server()
        s.phase = { ...RUNNING, freshness }
        const { m, look } = await mount(pane, s)
        const v = look(await until(m, 400_000))
        expect([words(v), v.facts?.includes('Observed head'), scoped(s).map(p => p.at - T0)])
          .toEqual([['CI unconfirmed', 'Observation time unknown.', null], true, pane === 'inspector' ? [0] : []])
        m.unmount()
      }
    })

    test(`${pane}: the served Refresh gate posts its pinned request once; while outstanding it reads Refreshing gate…, stays focusable and ignores repeats`, async () => {
      const s = new Server([])
      s.manual = true
      const { m } = await mount(pane, s)
      const button = () => find(m.render(), n => n.type === 'button' && n.props['data-action'] === 'run' && normText(n).startsWith('Refresh'))
      const before = button()
      expect(before === null ? null : [normText(before.node), before.node.props['disabled'], before.node.props['aria-disabled']]).toEqual(['Refresh gate', undefined, undefined])
      fire(before)
      await settle(m)
      const busy = button()
      expect(busy === null ? null : [normText(busy.node), busy.node.props['disabled'], busy.node.props['aria-disabled'], busy.node.props['aria-busy']])
        .toEqual(['Refreshing gate\u2026', undefined, 'true', 'true'])
      fire(busy)
      await settle(m)
      expect(s.manualPosts).toEqual([{ expected_head_sha: HEAD, workstream: WS, confirmed: true }])
      s.settleManual()
      await settle(m)
      const after = button()
      expect([after === null ? null : normText(after.node), s.manualPosts.length, scoped(s).filter(p => p.at >= DEADLINE).length]).toEqual(['Refresh gate', 1, 0])
    })

    test(`${pane}: historical gate facts name the snapshot's observed head, never the Unit's; none when the server records none`, async () => {
      const cases: [string, (s: Server) => void, string][] = [
        ['current evidence: the Unit head', () => undefined, `Head ${HEAD.slice(0, 7)}`],
        ['outdated: the head it observed', s => { s.head = OTHER; s.phase = OUTDATED }, `Observed head ${HEAD.slice(0, 7)}`],
        ['older backend: no observed head', s => { s.head = OTHER; s.legacy = true }, pane === 'inspector' ? 'Observed head —' : ''],
      ]
      for (const [name, arrange, expected] of cases) {
        jest.setSystemTime(T0)
        const s = new Server([])
        arrange(s)
        const { m, look } = await mount(pane, s)
        const facts = look().facts ?? ''
        expect([name, facts.includes(expected), facts.includes(OTHER.slice(0, 7))]).toEqual([name, true, false])
        m.unmount()
      }
    })
  }

  test('both panes with mixed cached observations: a newer observation sharing the failed deadline clears only the pane showing it', async () => {
    const s = new Server([])
    s.phase = OLDER_PASS
    s.replies = ['reject']
    ;(globalThis as Rec)['ResizeObserver'] = class { constructor(private readonly cb: (e: unknown[]) => void) {} observe() { this.cb([{ contentRect: { width: 260 } }]) } disconnect() { /* none */ } }
    const [pane, page] = mountAreas(['pane', 'page'], { focused: S, storage: makeStorage(), rest: s.rest }) as [Mounted, Mounted]
    hostCache(pane, page)
    setLocation(`#/factonio?tab=work&ws=${WS}&unit=pr%3A7&stage=merge_gate`)
    const both = { render: () => [pane.render(), page.render()] } as unknown as Mounted
    const look = (trees: unknown) => { const [r, i] = trees as [unknown, unknown]; return [rail(r).badge, inspector(i).badge] }
    await settle(both)
    expect(look(await until(both, 61_000))).toEqual(['CI refresh failed', 'CI refresh failed'])
    s.detailPhase = RUNNING  // the Inspector's detail read lands the newer pending observation; the list lags
    expect(look(await until(both, 100_000))).toEqual(['CI refresh failed', 'CI data expired'])
    s.phase = RUNNING
    s.detailPhase = null
    expect(look(await until(both, 130_000))).toEqual(['CI data expired', 'CI data expired'])
  })
})

describe('CI freshness identity schedule', () => {
  const unit = (key: string, head: string, freshness: Rec): Rec => ({ ...unitOf(RUNNING, false, head, key), ci_freshness: freshness })
  type U = Parameters<typeof ciView>[0] & object

  test('a late rejection qualifies only the Change, revision and observation it was about, whatever deadline others share', async () => {
    let fail: (e: unknown) => void = () => undefined
    const ctx = { rest: (_p: string, o?: PluginRestOptions) => (o?.method === 'POST' ? new Promise((_r, j) => { fail = j }) : Promise.resolve({})), onDispose: () => undefined } as unknown as PluginContext
    const client = { invalidateQueries: () => Promise.resolve() } as unknown as QueryClient
    const expired = { state: 'expired', last_ok_ms: T0 - 25_000, refresh_at_ms: T0 }
    const a = unit('pr:7', HEAD, expired)
    const seen: { request: { requesting: boolean; failed: ReadonlySet<string> } }[] = []
    const shown = { evidence: [evidenceOf(a as U)].flatMap(e => e ?? []), demand: true, listener: (c: typeof seen[number]) => { seen.push(c) } }
    const schedule = new CiSchedule(WS)
    schedule.subscribe(shown)
    schedule.update({ ctx, client, status: STATUS })
    jest.advanceTimersByTime(1)
    const others = [
      unit('pr:8', HEAD, expired),  // a sibling Change with the same deadline, shown after the request left
      unit('pr:7', OTHER, { ...expired, state: 'outdated' }),  // the same Change at another revision
      unit('pr:7', HEAD, { ...expired, last_ok_ms: T0 - 1_000 }),  // a newer observation of the same revision
    ]
    shown.evidence = [a, ...others].flatMap(u => evidenceOf(u as U) ?? [])
    schedule.update({ ctx, client, status: STATUS })
    fail({ status: 503 })
    await flush()
    const clock = { ...(seen.at(-1) ?? { request: { requesting: true, failed: new Set<string>() } }), nowMs: Date.now() }
    const word = (u: Rec) => compactWord(u as U, ciView(u as U, clock), 'Checking')
    expect([clock.request.requesting, word(a), ...others.map(word)]).toEqual([false, 'CI refresh failed', 'CI data expired', 'CI outdated', 'CI data expired'])
    schedule.dispose()
  })

  test('an unknown freshness descriptor yields no evidence (nothing to schedule or qualify); supported ones do', () => {
    const known = unit('pr:7', HEAD, { state: 'fresh', last_ok_ms: T0, refresh_at_ms: DEADLINE })
    const bad = [{ state: 'future_state', last_ok_ms: T0, refresh_at_ms: DEADLINE }, { state: 'fresh', last_ok_ms: 'x', refresh_at_ms: DEADLINE },
      { state: 'fresh', last_ok_ms: T0, refresh_at_ms: Number.NaN }, 'fresh']
    expect(evidenceOf(known as U)?.at).toBe(DEADLINE)
    for (const f of bad) expect(evidenceOf(unit('pr:7', HEAD, f as Rec) as U)).toBeNull()
  })
})
