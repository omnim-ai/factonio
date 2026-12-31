// A page form whose request ends after the owner left it for a Unit and came back (api/carried.ts): recorded, it is closed
// wherever it is shown now and cannot send that again; refused, it says why over what was typed.
// No JSX: this module loads before the harness mocks the jsx-runtime.
import { afterAll, afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { PluginContext, PluginRestOptions, UseQueryOptions } from '@hermes/plugin-sdk'
import { Hooks, atLocation, attachRefs, byAttr, deferred, env, expand, find, findAll, fire, get, hasCls, makeClient, mountArea, normText, tick } from './harness'
import type { HostNode, Mounted, QueryResult } from './harness'
import type { ActionV2 } from '../types/api.generated'

const { ActionControl } = await import('../components/ActionControl')
const { useKeptForms } = await import('../api/carried')
const { readLogFor } = await import('../api/reads')
const { v2Key } = await import('../api/v2')

type Rec = Record<string, unknown>
const h = (type: unknown, props: Rec, key: string | null = null): unknown => ({ type, props, key })
const settle = async () => { for (let i = 0; i < 5; i++) await tick() }
const REFUSED = Object.assign(new Error('422'), { status: 422, body: { detail: { code: 'refused', message: 'A check is still running.' } } })
const OUTCOMES = ['recorded', 'recorded, then the refresh fails', 'refused'] as const

// ===== The action controls, one by one =====
const HEAD = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'
const WHY: ActionV2['inputs'] = [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 200, initial: null }]
const offer = (over: Partial<ActionV2>): ActionV2 => ({
  kind: 'publish_change', label: 'Publish', consequence_label: 'Publishes it.', enabled: true, disabled_reason: null, endpoint: '/act', method: 'POST',
  pins: { repo: 'acme/api', change_id: 42, expected_head_sha: HEAD, verify_card_ids: ['t_1'], workstream: 'w' }, inputs: [], confirmation: 'confirm', accepts_idempotency_key: false, still_waits: null, ...over,
})
const COVERS = 'Accepts it. Covers 1 failure of Code Check.'
const INBOX = v2Key('inbox', 'global')

/** The copies `shown` (by key) of `action` on a page that keeps its forms. */
function page(action: ActionV2) {
  const answer = deferred<unknown>()
  const bodies: Rec[] = []
  const ctx = { rest: (_: string, o?: PluginRestOptions) => { bodies.push(o?.body as Rec); return bodies.length === 1 ? answer.promise : Promise.resolve({ ok: true }) } } as unknown as PluginContext
  let refreshed: () => unknown = () => ({ items: [] })
  const hooks = new Hooks()
  afterAll(() => { hooks.unmount() })
  let shown = ['a']
  const Page = () => { useKeptForms(ctx); return shown.map(k => h('section', { 'data-copy': k, children: h(ActionControl, { ctx, action }) }, k)) }
  const render = () => {
    env.hooks = hooks
    env.client = { ...makeClient(), invalidateQueries: async () => { await read(refreshed) } }
    const tree = expand(h(Page, {}))
    attachRefs(tree, [])
    hooks.gc()
    hooks.flush()
    return tree
  }
  const copy = (k: string) => get(render(), byAttr('data-copy', k), k)
  const has = (act: string, k = 'a') => find(copy(k), byAttr('data-action', act)) !== null
  const press = (act: string, k = 'a') => { fire(find(copy(k), byAttr('data-action', act))) }
  const type = (name: string, value: string, k = 'a') => { (get(copy(k), n => n.props['name'] === name || n.props['data-action'] === name).props['onChange'] as (e: unknown) => void)({ target: { value } }) }
  const typed = (k = 'a') => find(copy(k), byAttr('name', 'why'))?.node.props['value'] ?? null
  const show = (...keys: string[]) => { shown = keys; render(); render() }
  const read = async (data: () => unknown) => { await readLogFor(ctx).track(INBOX, data).catch(() => undefined) }
  const offered = () => ({ items: [{ id: 'i', needs_you: true, lane: 'needs_you', actions: [action] }] })
  const end = async (how: (typeof OUTCOMES)[number]) => {
    if (how === 'recorded, then the refresh fails') refreshed = () => { throw new Error('503') }
    if (how === 'refused') answer.reject(REFUSED)
    else answer.resolve({ ok: true })
    await settle()
  }
  return { bodies, copy, has, press, type, typed, show, read, offered, end, text: (k = 'a') => normText(copy(k)) }
}
type Page = ReturnType<typeof page>

const CONTROLS = {
  'a confirmation': { action: offer({ inputs: WHY }), send: (p: Page) => { p.press('open-confirm'); p.type('why', 'Fine.'); p.press('confirm') }, open: 'confirm', kept: 'Fine.' },
  'a confirmation that may be sent again': { action: offer({ kind: 'add_evidence', inputs: WHY }), send: (p: Page) => { p.press('open-confirm'); p.type('why', 'Fine.'); p.press('confirm') }, open: 'confirm', kept: 'Fine.' },
  'a reasoned hold': { action: offer({ kind: 'countersign', consequence_label: COVERS, inputs: WHY, confirmation: 'hold_or_sha', accepts_idempotency_key: true }), open: 'hold', kept: 'Fine.',
    send: (p: Page) => { p.press('open-confirm'); p.type('why', 'Fine.'); p.press('type-sha'); p.type('sha', HEAD); p.press('confirm-sha') } },
  'a hold with a typed SHA': { action: offer({ kind: 'land_change', confirmation: 'hold_or_sha' }), open: 'sha', kept: null, send: (p: Page) => { p.press('type-sha'); p.type('sha', HEAD) } },
} as const

describe('an action left for a Unit while its request runs', () => {
  for (const [name, c] of Object.entries(CONTROLS)) {
    for (const how of OUTCOMES) {
      test(`${name}: ${how}`, async () => {
        const p = page(c.action)
        await p.read(p.offered)
        c.send(p)
        await settle()
        expect(p.bodies.length).toBe(1)
        p.show()
        p.show('a')
        expect([p.has(c.open), p.text().includes('Sending\u2026')]).toEqual([true, true])
        await p.end(how)
        if (how === 'refused') {
          expect([p.has(c.open), p.typed(), p.text().includes('A check is still running.')]).toEqual([true, c.kept, true])
          return
        }
        expect(p.has(c.open)).toBe(false)
        // Asked anew on the very same terms, it starts closed and empty.
        if (how === 'recorded') await p.read(p.offered)
        await settle()
        p.show()
        p.show('a')
        expect([p.has(c.open), p.bodies.length]).toEqual([false, 1])
        if (how === 'recorded' && c.kept !== null) {
          p.press('open-confirm')
          expect(p.typed()).toBe('')
        }
      })
    }
  }

  test('a refusal that comes while the Unit is on show is said on the way back, over the typed reason', async () => {
    const p = page(CONTROLS['a confirmation'].action)
    CONTROLS['a confirmation'].send(p)
    await settle()
    p.show()
    await p.end('refused')
    p.show('a')
    expect([p.has('confirm'), p.typed(), p.text().includes('A check is still running.')]).toEqual([true, 'Fine.', true])
  })

  test('two copies on show keep their own text, also when the one that sent is gone; only what took its place is closed', async () => {
    const p = page(CONTROLS['a confirmation that may be sent again'].action)
    p.show('a', 'b')
    p.press('open-confirm', 'b')
    p.type('why', 'Another.', 'b')
    CONTROLS['a confirmation that may be sent again'].send(p)
    expect([p.typed('a'), p.typed('b')]).toEqual(['Fine.', 'Another.'])
    await settle()
    p.show('b')
    p.show('b', 'c')
    expect(p.has('confirm', 'c')).toBe(true)
    await p.end('recorded')
    expect([p.typed('b'), p.has('confirm', 'c')]).toEqual(['Another.', false])
  })
})

// ===== The controls of a Workstream's detail =====
type Opts = UseQueryOptions<unknown>
const NOW = Date.now()
const WS = 'signal-orchard'
const HERE = `#/factonio?tab=work&ws=${WS}`
const UNIT = `${HERE}&unit=pr%3A1`
const CAPS = ['v2_inbox', 'v2_meta_taxonomy', 'v2_repos', 'v2_work_active', 'v2_workstreams', 'workstream_done', 'workstream_pause', 'workstream_resume', 'rejection_dismissal']
const PAUSE = { decision_id: 'd_1', paused_at_ms: NOW, actor: 'owner', why: null, pending_decisions: 0, review_href: '/factonio?tab=ledger', running: [], held: [], forge_operations: [] }
const PAUSED = { paused: true, status_label: 'Paused', tone: 'muted', pause: PAUSE }
const unit = { key: 'pr:1', title: 'Repair', state: 'human', spine: ['pass', 'pass', 'pass', 'pending'], badge: 'Verified', tone: 'info', activity: 'running', change: null, featured_stage: 'build', status_line: 'Running',
  stage_flow: [], checks: [], merge_gate: null, rounds: [], panel: null, countersign: null, actions: [], active_seconds: 60, wall_seconds: 0, anchor_epoch_ms: null, live_anchors_ms: [], need: null, queue_reason: null }
const detailOf = (over: Rec) => ({ workstream: WS, title: 'Signal Orchard', repo: 'synthetic/orchard', mode: 'feature', status: 'in_progress', status_label: 'In progress', tone: 'info', framing: { define: 'done', design: 'skipped' },
  planned_units: 1, done_units: 0, running_count: 1, needs_you_count: 0, latest_activity_ms: NOW, created_ms: NOW, version: 'v', units: [unit], dependency_plan: null, arenas: [], actions: [], paused: false,
  work_view: { open: [{ key: 'pr:1', status_label: 'Running', blocked_reason: null, item_ids: [] }], planned: [], done: [], item_ids: [], uncertain: null }, ...over })
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
let over: Rec = {}
let items: unknown[] = []

/** The Work page over one Workstream; `rest` answers only its owner requests. */
function work() {
  const answers: Deferred[] = []
  const m = mountArea('page', { rest: path => { if (path === '/v2/refresh' || path.startsWith('/v2/')) return {}; const d = deferred<unknown>(); answers.push(d); return d.promise } })
  const at = (hash = HERE) => atLocation(hash, () => { m.render(); return get(m.render(), hasCls('fc2-work-detail'), 'detail') })
  const press = (name: string, hash = HERE) => { fire(find(at(hash), byAttr('data-action', name))) }
  return { m, answers, at, press, sent: (path: string) => sentTo(m, path) }
}
type Deferred = ReturnType<typeof deferred<unknown>>
const sentTo = (m: Mounted, path: string) => m.posts().filter(r => r.path.endsWith(path)).length
const has = (tree: HostNode, name: string) => find(tree, byAttr('data-action', name)) !== null

beforeEach(() => {
  over = {}
  items = []
  const reads: Record<string, () => QueryResult> = {
    status: () => ok({ ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: null }), taxonomy: () => ok({ version: '1', decision_types: [], results: [], categories: [], inbox_kinds: [], phases: [], stages: [], workstream_statuses: [] }),
    repos: () => ok({ defaults: {}, repos: [] }), inbox: () => ok({ scope: 'global', version: 'i', summary: { need_you_count: items.length, running_count: 0, preview: [] }, items }), workstream: () => ok(detailOf(over)),
    work: () => ok({ groups: ['needs_you', 'in_progress', 'finished', 'idle', 'maintenance'].map(kind => ({ kind, count: 0, rows: [] })), active_count: 0, all_count: 1, decision_count: 0, outside: { count: 0, rows: [], decision_count: 0 }, partial: false }),
  }
  env.queryData = { v2: (o: Opts) => reads[String(o.queryKey[2])]?.() ?? { data: undefined, isLoading: true, isError: false } }
})
afterEach(() => { env.queryData = {} })

describe('the Workstream menu left for a Unit while its request runs', () => {
  const start = async () => {
    const w = work()
    for (const name of ['ws-menu', 'ws-done', 'confirm-done']) w.press(name)
    await settle()
    w.at(UNIT)
    expect([has(w.at(), 'confirm-done'), get(w.at(), byAttr('data-action', 'confirm-done')).props['disabled']]).toEqual([true, true])
    return w
  }

  test('Mark Done recorded: its confirmation closes, whether or not the Workstream is read again', async () => {
    const w = await start()
    w.answers[0]?.resolve({ ok: true })
    await settle()
    expect([has(w.at(), 'confirm-done'), w.sent('/done')]).toEqual([false, 1])
    w.at(UNIT)
    expect(has(w.at(), 'confirm-done')).toBe(false)
  })

  test('Mark Done recorded: another confirmation opened meanwhile stays', async () => {
    const w = await start()
    for (const name of ['cancel-done', 'ws-menu', 'ws-archive']) w.press(name)
    expect(has(w.at(), 'confirm-archive')).toBe(true)
    w.answers[0]?.resolve({ ok: true })
    await settle()
    expect([has(w.at(), 'confirm-archive'), has(w.at(), 'confirm-done')]).toEqual([true, false])
  })

  test('Mark Done refused: the confirmation says why and can be sent again', async () => {
    const w = await start()
    w.answers[0]?.reject(REFUSED)
    await settle()
    expect([has(w.at(), 'confirm-done'), normText(w.at()).includes('A check is still running.')]).toEqual([true, true])
    w.press('confirm-done')
    await settle()
    expect(w.sent('/done')).toBe(2)
  })
})

describe('the pause confirmation left for a Unit while its request runs', () => {
  const start = async () => {
    const w = work()
    for (const name of ['pause', 'confirm-pause']) w.press(name)
    await settle()
    w.at(UNIT)
    expect(get(w.at(), byAttr('data-action', 'confirm-pause')).props['disabled']).toBe(true)
    return w
  }

  test('recorded, it closes even when the refresh failed; refused, it says why', async () => {
    const done = await start()
    done.answers[0]?.resolve({ ok: true })
    await settle()
    expect([has(done.at(), 'confirm-pause'), done.sent('/pause')]).toEqual([false, 1])
    const no = await start()
    no.answers[0]?.reject(REFUSED)
    await settle()
    expect([has(no.at(), 'confirm-pause'), normText(no.at()).includes('A check is still running.')]).toEqual([true, true])
  })

  test('a Resume confirmation opened before the Pause has ended stays open', async () => {
    const w = await start()
    over = PAUSED
    w.press('resume')
    expect(has(w.at(), 'confirm-resume')).toBe(true)
    w.answers[0]?.resolve({ ok: true })
    await settle()
    expect(has(w.at(), 'confirm-resume')).toBe(true)
  })

  test('its note in a Unit leads to the summary', () => {
    over = PAUSED
    const w = work()
    w.press('open-pause', UNIT)
    w.m.render()
    w.m.render()
    expect(w.m.focusLog.at(-1)).toBe('fc2-pause-h')
  })
})

describe('an intervention card left for a Unit while its request runs', () => {
  const item = (id: string, more: Rec) => ({ id, kind: 'reply_blocked', needs_you: true, lane: 'needs_you', lane_reason: null, title: 'Files', sentence: 'Files are missing.', context: null, reason: null, workstream: WS,
    unit_key: null, repo: 'orchard', card_id: 't_1', created_ms: NOW, deep_link: '', in_session: null, actions: [], ...more })

  test('the answer of Check again shows on the card in its place; a refusal says why', async () => {
    const condition = { code: 'role_drift', reported_ms: NOW - 7_200_000, check: 'present', checked_ms: NOW - 3_600_000, repo: 'orchard', facts: ['AGENTS.md'], facts_withheld: 0 }
    items = [item('files', { actions: [offer({ kind: 'recheck_blocker', label: 'Check again', confirmation: 'none', pins: { item_id: 'files' } })],
      intervention: { type: 'blocker', provenance: 'structured', unavailable_reason: null, request_key: 'k', headline: 'Files', why: 'Changed.', who_can_act: 'You', options: [], recommendation: null, responses: [], condition, parked: null, replies_since: 0, message_clipped: false, goal: null, answer: null } })]
    const card = (tree: HostNode) => normText(get(tree, byAttr('data-id', 'files')))
    const run = async (end: (d: Deferred | undefined) => void) => {
      const w = work()
      const before = card(w.at())
      w.press('run')
      await settle()
      w.at(UNIT)
      w.at()
      end(w.answers[0])
      await settle()
      return [before, card(w.at())] as const
    }
    const [old, now] = await run(d => { d?.resolve({ ok: true, check: 'present', checked_ms: NOW }) })
    expect(old).toContain('Checked 1h 0m ago')
    expect(now).toContain('Checked just now')
    expect((await run(d => { d?.reject(REFUSED) }))[1]).toContain('A check is still running.')
  })

  test('a rejection\u2019s handoff waits while its Countersign runs, and is as it was once that is refused', async () => {
    const sign = offer({ kind: 'countersign', label: 'Countersign', consequence_label: COVERS, inputs: WHY, confirmation: 'hold_or_sha', accepts_idempotency_key: true })
    const choice = { action: offer({ kind: 'dismiss_rejection', label: 'Dismiss', pins: { choice: 'dismiss', version: '1' } }), terms: 'Terms.', review: 'Code Check', review_path: '/review/1' }
    items = [item('rej', { kind: 'review_rejection', actions: [sign], rejection_choice: choice })]
    for (const refused of [true, false]) {
      const w = work()
      const open = () => findAll(w.at(), byAttr('data-part', 'rejection-handoff')).length
      const type = (name: string, value: string) => { (get(w.at(), n => n.props['name'] === name || n.props['data-action'] === name).props['onChange'] as (e: unknown) => void)({ target: { value } }) }
      w.press('review-rejection')
      expect(open()).toBe(1)
      w.press('open-confirm')
      type('why', 'Fine.')
      w.press('type-sha')
      type('sha', HEAD)
      w.press('confirm-sha')
      await settle()
      w.at(UNIT)
      expect(open()).toBe(0)
      if (refused) w.answers[0]?.reject(REFUSED)
      else w.answers[0]?.resolve({ ok: true })
      await settle()
      expect([refused, open(), w.sent('/act')]).toEqual([refused, refused ? 1 : 0, 1])
    }
  })
})
