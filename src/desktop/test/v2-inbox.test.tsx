// The Work tab's gates (page-work-tab): landing tab with the global need-you badge, "Needs you · N" then the
// collapsible "Being handled · N" as rows that select a gate, the master-detail selection (default, `?item=`, the
// `inbox` / `workstreams` aliases, Back to Work, a closed gate), the gate detail (served text, facts, actions and links,
// "Reply in chat", "Archive workstream…"), the empty state and the loading / error / unsupported states.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { atLocation, byAttr, env, find, findAll, fire, get, hasCls, mountArea, normText, patchHost, tick } from './harness'

type Opts = UseQueryOptions<unknown>
type Rec = Record<string, unknown>

const WS = 'acme-api-i42'
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const CAPS = ['v2_inbox', 'v2_meta_taxonomy', 'v2_workstreams']
const statusOf = (caps: string[] = CAPS) => ({ ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: caps, attention: null })
const TAXONOMY = {
  version: '1', decision_types: [], results: [], categories: [], stages: [], workstream_statuses: [], phases: [],
  inbox_kinds: [{ code: 'land_change', label: 'Land change' }, { code: 'reply_blocked', label: 'Reply to blocked card' }],
}

const action = (over: Rec = {}) => ({
  kind: 'land_change', label: 'Land change', consequence_label: 'Merges change 42.', enabled: true, disabled_reason: null, endpoint: '/land-change',
  method: 'POST', pins: { repo: 'acme/api', change_id: 42 }, inputs: [], confirmation: 'none', accepts_idempotency_key: false, ...over,
})

const item = (over: Rec = {}) => ({
  id: 'land_change-0000000000000001', kind: 'land_change', needs_you: true, title: 'PR #42 is ready to land',
  sentence: 'A verified Change with a green Merge Gate waits for you to land it.', context: 'Acme API retries', workstream: WS,
  unit_key: 'pr:42', repo: 'acme-api', card_id: 't_aaaa1111', created_ms: Date.now() - 5 * 60000, deep_link: `/v2/workstreams/${WS}`,
  actions: [action()], ...over,
})

const LAND = item()
const REPLY = item({
  id: 'reply_blocked-0000000000000002', kind: 'reply_blocked', title: 'Which retry budget applies?', sentence: 'A worker is blocked and waits for your reply.',
  context: 'Blocked: 3 or 5 retries?', unit_key: 'pr:43', card_id: 't_bbbb2222', actions: [],
})
const REPLY_2 = { ...REPLY, id: 'reply_blocked-0000000000000007', title: 'Which base branch?', card_id: 't_cccc3333' }
const HARNESS = item({
  id: 'approve_harness-0000000000000003', kind: 'approve_harness', title: 'Approve the harness of acme-api', workstream: null, unit_key: null, card_id: null,
  sentence: 'The live .factonio/ harness is not approved; Mechanical Verification waits for you.', context: null, created_ms: null,
  actions: [action({ kind: 'approve_harness', label: 'Approve harness', endpoint: '/repos/acme-api/harness/approve', pins: { expected_digest: 'feedbeef00' } })],
})
const AUDIT = item({ id: 'audit_finding-0000000000000004', kind: 'audit_finding', title: 'Override (gate loosening)', unit_key: null, actions: [] })
const AUDIT_LOOSE = item({ id: 'audit_finding-0000000000000005', kind: 'audit_finding', title: 'Accept risk (weak evidence)', workstream: null, unit_key: null, actions: [] })
const HANDLED = item({
  id: 'review_rejection-0000000000000006', kind: 'review_rejection', needs_you: false, title: 'Rail unit', sentence: 'Verification did not pass this unit; countersign the round to accept it.',
  context: 'A Build retry is running.', unit_key: 'pr:44',
  actions: [action({ kind: 'countersign', label: 'Countersign', enabled: false, disabled_reason: 'A Build retry is running; countersign opens when it ends.', endpoint: '/countersign' })],
})

const inboxOf = (items: unknown[], need = items.filter(i => (i as Rec)['needs_you']).length, running = 0) =>
  ({ scope: 'global', version: 'i1', summary: { need_you_count: need, running_count: running, preview: [] }, items })

let seen: Opts[] = []

/** Answer `/status`, the taxonomy and the global inbox; every other `/v2` query stays loading. */
function v2Env(inbox: QueryResult, { caps = CAPS }: { caps?: string[] } = {}): void {
  seen = []
  const answers: Record<string, QueryResult> = { status: ok(statusOf(caps)), taxonomy: ok(TAXONOMY), inbox }
  env.queryData = { v2: (o: Opts) => { seen.push(o); return answers[String(o.queryKey[2])] ?? LOADING } }
}

/** Re-render under the live route (twice, so effects settle). */
const again = (m: Mounted): unknown => { m.render(); return m.render() }

/** Move to `hash`, then render. */
const at = (m: Mounted, hash: string): unknown => atLocation(hash, () => again(m))

const panel = (tree: unknown): HostNode => get(tree, byAttr('role', 'tabpanel'), 'tab panel')
const list = (tree: unknown): HostNode => get(tree, hasCls('fc2-work-list'), 'work list')
const detail = (tree: unknown): HostNode => get(tree, hasCls('fc2-work-detail'), 'work detail')
const picks = (tree: unknown) => findAll(tree, hasCls('fc2-pick')).map(h => h.node)
const pickById = (tree: unknown, id: string) => get(tree, n => hasCls('fc2-pick')(n) && n.props['data-id'] === id, `pick ${id}`)
const gateSections = (tree: unknown) => findAll(list(tree), n => hasCls('fc2-sec')(n) && n.props['data-section'] !== 'workstreams').map(h => ({
  section: h.node.props['data-section'], head: normText(get(h.node, hasCls('fc2-sec-head'))), ids: picks(h.node).map(n => n.props['data-id']),
}))
const links = (n: HostNode) => findAll(n, byAttr('data-action', 'open-link')).map(h => [normText(h.node), h.node.props['data-href']])
const picked = (tree: unknown) => get(tree, hasCls('fc2-work')).props['data-picked']
const gate = (tree: unknown) => get(detail(tree), hasCls('fc2-work-item'), 'gate detail')

beforeEach(() => {
  env.navigations.length = 0
  env.notifications.length = 0
})
afterEach(() => { env.queryData = {} })

describe('Work tab: gates', () => {
  test('lands on Work; the tab carries the global need-you count from GET /v2/inbox?scope=global', async () => {
    v2Env(ok(inboxOf([LAND, REPLY, HANDLED])))
    const m = mountArea('page')
    const tree = at(m, '#/factonio')
    expect(panel(tree).props['data-tab']).toBe('work')
    const tab = get(tree, byAttr('id', 'fc2-tab-work'))
    expect([normText(tab), get(tab, byAttr('data-badge', 'need-you')).props['aria-label']]).toEqual(['Work 2', '2 need you'])
    const q = seen.filter(o => o.queryKey[2] === 'inbox')
    expect(q.length).toBeGreaterThan(1)
    expect(new Set(q.map(o => JSON.stringify(o.queryKey)))).toEqual(new Set([JSON.stringify(['factonio', 'v2', 'inbox', 'global'])]))
    m.rests.length = 0
    await q[0]?.queryFn({} as never)
    expect(m.rests.map(r => r.path)).toEqual(['/v2/inbox?scope=global'])
    // Zero (or not loaded) shows no badge.
    v2Env(ok(inboxOf([HANDLED])))
    expect(find(at(mountArea('page'), '#/factonio'), byAttr('data-badge', 'need-you'))).toBeNull()
    v2Env(LOADING)
    expect(normText(get(at(mountArea('page'), '#/factonio'), byAttr('id', 'fc2-tab-work')))).toBe('Work')
  })

  test('"Needs you · N" then the open, collapsible "Being handled · N (nothing needed from you)", in served order', () => {
    v2Env(ok(inboxOf([LAND, REPLY, HARNESS, HANDLED])))
    const m = mountArea('page')
    let tree = at(m, '#/factonio?tab=work')
    expect(gateSections(tree)).toEqual([
      { section: 'needs-you', head: 'Needs you · 3', ids: [LAND.id, REPLY.id, HARNESS.id] },
      { section: 'being-handled', head: 'Being handled · 1 (nothing needed from you)', ids: [HANDLED.id] },
    ])
    expect(find(tree, byAttr('data-empty', 'inbox'))).toBeNull()
    const handled = get(list(tree), byAttr('data-section', 'being-handled'))
    expect(get(handled, hasCls('fc2-disc-btn')).props['aria-expanded']).toBe('true')
    fire(find(handled, hasCls('fc2-disc-btn')))
    tree = again(m)
    expect([get(list(tree), hasCls('fc2-disc-btn')).props['aria-expanded'], find(list(tree), byAttr('data-id', HANDLED.id)), env.navigations]).toEqual(['false', null, []])
  })

  test('a row is its title over kind · repository · age (being handled: its served sentence); no actions in the list', () => {
    v2Env(ok(inboxOf([LAND, HARNESS, HANDLED])))
    const tree = at(mountArea('page'), '#/factonio?tab=work')
    const row = (id: string) => [normText(get(pickById(tree, id), hasCls('fc2-pick-title'))), normText(get(pickById(tree, id), hasCls('fc2-pick-sub'))), get(pickById(tree, id), n => n.type === 'svg').props['aria-label']]
    expect(row(LAND.id)).toEqual(['PR #42 is ready to land', 'Land change · acme-api · 5m ago', 'Needs you'])
    // An unknown kind label renders the raw code; a dateless item has no age.
    expect(row(HARNESS.id)).toEqual(['Approve the harness of acme-api', 'approve_harness · acme-api', 'Needs you'])
    expect(row(HANDLED.id)).toEqual(['Rail unit', HANDLED.sentence, 'Being handled'])
    expect(findAll(list(tree), hasCls('fc2-act'))).toEqual([])
  })

  test('master-detail: the first needs-you gate is the default detail; a row picks its gate and keeps the list filters', () => {
    v2Env(ok(inboxOf([HANDLED, LAND, HARNESS])))
    const m = mountArea('page')
    let tree = at(m, '#/factonio?tab=work&status=done')
    // Default: not picked (a narrow page shows the list alone), the first needs-you row reads as current.
    expect([picked(tree), gate(tree).props['data-id'], pickById(tree, LAND.id).props['aria-current'], m.focusLog]).toEqual(['false', LAND.id, 'true', []])
    fire(find(list(tree), n => hasCls('fc2-pick')(n) && n.props['data-id'] === HARNESS.id))
    expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&item=${HARNESS.id}&status=done`)
    tree = at(m, `#/factonio?tab=work&item=${HARNESS.id}&status=done`)
    expect([picked(tree), gate(tree).props['data-id'], pickById(tree, HARNESS.id).props['aria-current'], pickById(tree, LAND.id).props['aria-current']]).toEqual(['true', HARNESS.id, 'true', undefined])
    // A pick moves focus to the detail once (the list it was made in may be hidden).
    expect(m.focusLog).toEqual(['Selected work'])
    again(m)
    expect(m.focusLog).toEqual(['Selected work'])
    fire(find(detail(tree), byAttr('data-action', 'back-to-work')))
    expect(env.navigations.at(-1)).toBe('/factonio?tab=work&status=done')
    // Nothing needs you and nothing routed: nothing is selected.
    v2Env(ok(inboxOf([HANDLED])))
    expect(normText(get(detail(at(mountArea('page'), '#/factonio?tab=work')), byAttr('data-empty', 'not-found')))).toBe('Nothing is selected Pick a gate or a workstream on the left.')
  })

  test('legacy ?tab=inbox&item= opens the same gate in Work; a gate that has since closed says so', () => {
    v2Env(ok(inboxOf([LAND, HARNESS])))
    const legacy = at(mountArea('page'), `#/factonio?tab=inbox&item=${HARNESS.id}`)
    expect([panel(legacy).props['data-tab'], picked(legacy), gate(legacy).props['data-id']]).toEqual(['work', 'true', HARNESS.id])
    const m = mountArea('page')
    const closed = detail(at(m, '#/factonio?tab=work&item=gone-1'))
    expect(normText(closed)).toBe('Back to Work That gate is closed It was handled since this link was made.')
    fire(find(closed, byAttr('data-action', 'back-to-work')))
    expect(env.navigations.at(-1)).toBe('/factonio?tab=work')
  })

  test('the gate detail: title, sentence, context, facts, actions only when it needs you, and its ways out', () => {
    v2Env(ok(inboxOf([LAND, HARNESS, AUDIT, AUDIT_LOOSE, HANDLED])))
    const open = (id: string) => gate(at(mountArea('page'), `#/factonio?tab=work&item=${id}`))
    const land = open(LAND.id)
    expect([normText(get(land, hasCls('fc2-view-title'))), normText(get(land, hasCls('fc2-sub'))), normText(get(land, hasCls('fc2-item-context')))])
      .toEqual(['PR #42 is ready to land', LAND.sentence, 'Acme API retries'])
    expect(normText(land)).toContain('Workstream acme-api-i42 Unit pr:42 Repository acme-api Card t_aaaa1111')
    expect(findAll(land, hasCls('fc2-act')).map(h => [h.node.props['data-kind'], normText(get(h.node, n => n.type === 'button'))])).toEqual([['land_change', 'Land change']])
    expect(links(land)).toEqual([['Open in the Inspector', `/factonio?tab=work&ws=${WS}&unit=pr%3A42`]])
    fire(find(land, byAttr('data-action', 'open-link')))
    expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&ws=${WS}&unit=pr%3A42`)
    // A being-handled gate shows its served sentence and no control.
    const handled = open(HANDLED.id)
    expect([handled.props['data-needs'], findAll(handled, hasCls('fc2-act')), normText(get(handled, hasCls('fc2-sub')))]).toEqual(['false', [], HANDLED.sentence])
    // Deep links: harness → Open harness, audit → View in the Ledger (plus the Inspector when it names a workstream).
    expect(links(open(HARNESS.id))).toEqual([['Open harness', '/factonio?tab=settings&repo=acme-api&harness=1']])
    expect(links(open(AUDIT.id))).toEqual([['Open in the Inspector', `/factonio?tab=work&ws=${WS}`], ['View in the Ledger', '/factonio?tab=ledger&preset=flagged']])
    expect(links(open(AUDIT_LOOSE.id))).toEqual([['View in the Ledger', '/factonio?tab=ledger&preset=flagged']])
  })

  test('reply_blocked offers Reply in chat: composer prefill (never sent), else clipboard, with feedback', async () => {
    v2Env(ok(inboxOf([REPLY, REPLY_2, LAND])))
    const hash = `#/factonio?tab=work&item=${REPLY.id}`
    const prompt = 'Re: Factonio card t_bbbb2222 (Which retry budget applies?)\n> Blocked: 3 or 5 retries?\n\nMy answer: '
    expect(find(at(mountArea('page'), `#/factonio?tab=work&item=${LAND.id}`), byAttr('data-action', 'reply-in-chat'))).toBeNull()
    const drafts: unknown[][] = []
    const restore = patchHost({ composer: { insertText: async (...a: unknown[]) => { drafts.push(a); return true }, focus: () => undefined, submit: () => { throw new Error('never submit') } } })
    try {
      const m = mountArea('page')
      fire(find(at(m, hash), byAttr('data-action', 'reply-in-chat')))
      await tick()
      const fb = get(get(at(m, hash), hasCls('fc2-reply')), byAttr('role', 'status'))
      expect([drafts, fb.props['data-placed'], normText(fb)]).toEqual([[[null, prompt, { mode: 'block' }]], 'composer', 'Reply started in the chat composer. Finish it there and send it.'])
      // Another reply_blocked gate in the same detail starts without the previous gate's feedback.
      const other = get(at(m, `#/factonio?tab=work&item=${REPLY_2.id}`), hasCls('fc2-reply'))
      const fresh = get(other, byAttr('role', 'status'))
      expect([fresh.props['data-placed'], normText(fresh)]).toEqual([undefined, ''])
    } finally { restore() }
    const clip: string[] = []
    const noComposer = patchHost({ composer: {} })
    try {
      const m = mountArea('page', { ctx: { os: { writeClipboard: async (t: string) => { clip.push(t); return true } } } })
      fire(find(at(m, hash), byAttr('data-action', 'reply-in-chat')))
      await tick()
      const fb = get(get(at(m, hash), hasCls('fc2-reply')), byAttr('role', 'status'))
      expect([clip, fb.props['data-placed']]).toEqual([[prompt], 'clipboard'])
      expect(normText(fb)).toContain('the reply prompt is on your clipboard')
    } finally { noComposer() }
  })

  test('empty: "Nothing needs you"; being-handled items still list under the calm card', () => {
    v2Env(ok(inboxOf([], 0, 3)))
    const empty = list(at(mountArea('page'), '#/factonio?tab=work'))
    expect(get(empty, byAttr('data-state', 'empty'))).toBeTruthy()
    expect(normText(get(empty, byAttr('data-empty', 'inbox')))).toBe('Nothing needs you 3 units are moving without you. New gates appear here and on the Beacon.')
    v2Env(ok(inboxOf([HANDLED], 0, 0)))
    const tree = at(mountArea('page'), '#/factonio?tab=work')
    expect(normText(get(list(tree), hasCls('fc2-calm-title')))).toBe('Nothing needs you')
    expect(normText(get(list(tree), byAttr('data-empty', 'inbox')))).toContain('The factory is idle.')
    expect(gateSections(tree).map(s => s.head)).toEqual(['Being handled · 1 (nothing needed from you)'])
  })

  test('the quiet audit link shows once under the gates when summary.audit_count > 0, also under the calm card', () => {
    const foot = (summary: Rec, items: unknown[] = [LAND]) => {
      v2Env(ok({ ...inboxOf(items), summary: { ...inboxOf(items).summary, ...summary } }))
      return findAll(list(at(mountArea('page'), '#/factonio?tab=work')), hasCls('fc2-audit-link')).map(h => [normText(h.node), h.node.props['href']])
    }
    expect(foot({ audit_count: 2 })).toEqual([['2 audit findings \u2197', '/factonio?tab=ledger&preset=flagged']])
    expect(foot({ audit_count: 1 }, [])).toEqual([['1 audit finding \u2197', '/factonio?tab=ledger&preset=flagged']])
    expect([foot({ audit_count: 0 }), foot({})]).toEqual([[], []])
  })

  test('a gate naming a workstream offers "Archive workstream…": inline confirmation, server refusal shown, /v2 refetched', async () => {
    const refusal = { status: 409, body: { detail: { ok: false, refused: true, error: 'The workstream has running cards.', code: 'conflict', message: 'The workstream has running cards.' } } }
    v2Env(ok(inboxOf([LAND, HARNESS])))
    const m = mountArea('page', { rest: () => Promise.reject(refusal) })
    const body = (id: string) => gate(at(m, `#/factonio?tab=work&item=${id}`))
    expect(find(body(HARNESS.id), byAttr('data-action', 'ws-archive'))).toBeNull()
    expect(normText(get(body(LAND.id), byAttr('data-action', 'ws-archive')))).toBe('Archive workstream\u2026')
    fire(find(body(LAND.id), byAttr('data-action', 'ws-archive')))
    expect(m.posts()).toEqual([])
    fire(find(body(LAND.id), byAttr('data-action', 'cancel-archive')))
    expect(find(body(LAND.id), byAttr('data-action', 'confirm-archive'))).toBeNull()
    fire(find(body(LAND.id), byAttr('data-action', 'ws-archive')))
    fire(find(body(LAND.id), byAttr('data-action', 'confirm-archive')))
    await tick()
    expect(m.posts()).toEqual([{ path: `/workstreams/${WS}/archive`, opts: { method: 'POST', body: { confirmed: true } } }])
    expect([normText(get(body(LAND.id), byAttr('role', 'alert'))), m.client.invalidated, env.notifications.at(-1)])
      .toEqual(['The workstream has running cards.', ['factonio/v2'], { kind: 'error', message: 'The workstream has running cards.' }])
  })

  test('loading, error (server message), stale content with the paused note, and an older backend', () => {
    const state = (r: QueryResult, caps?: string[]) => {
      v2Env(r, caps === undefined ? {} : { caps })
      return list(at(mountArea('page'), '#/factonio?tab=work'))
    }
    expect(get(state(LOADING), hasCls('fc2-state')).props['data-state']).toBe('loading')
    const err = { data: undefined, isLoading: false, isError: true, error: new Error('503: {"detail":{"code":"store_unavailable","message":"kanban.db is unreadable."}}') } as QueryResult
    const failed = get(state(err), hasCls('fc2-state'))
    expect([failed.props['data-state'], failed.props['role'], normText(failed)]).toEqual(['error', 'alert', 'kanban.db is unreadable.'])
    const stale = state({ data: inboxOf([LAND]), isLoading: false, isError: true } as QueryResult)
    expect([normText(get(stale, hasCls('fc2-note'))), picks(stale).length]).toEqual(['Live updates paused · retrying', 1])
    const old = get(state(ok(inboxOf([LAND])), ['v2_workstreams']), byAttr('data-state', 'unsupported'))
    expect([normText(old), old.props['data-missing']]).toEqual(['Needs you needs a newer Factonio backend. Update Factonio, then reload Hermes. Nothing is shown until then.', 'v2_inbox'])
    // The inbox query is never enabled without v2_inbox.
    expect(seen.filter(o => o.queryKey[2] === 'inbox').every(o => o.enabled === false)).toBe(true)
    // A routed gate keeps `Back to Work` (with the list filters) above its loading and error states.
    for (const r of [LOADING, err]) {
      v2Env(r)
      const d = detail(at(mountArea('page'), '#/factonio?tab=work&status=done&item=x'))
      expect(findAll(d, hasCls('fc2-state')).length).toBe(1)
      fire(find(d, byAttr('data-action', 'back-to-work')))
      expect(env.navigations.at(-1)).toBe('/factonio?tab=work&status=done')
    }
  })
})

// --- served lanes: Needs you, Being handled, Maintenance ---------------------------------------------------

const { laneOf, inLane } = await import('../api/lanes')
const lane = <T extends object>(o: T, served: string, reason: string | null = null) => ({ ...o, lane: served, lane_reason: reason })
const COUNTERSIGN = action({ kind: 'countersign', label: 'Countersign', endpoint: '/countersign' })
const MAINT = Array.from({ length: 4 }, (_, i) => lane(item({ id: `review_rejection-m${i}`, kind: 'review_rejection', needs_you: false, title: `Merged change ${i}`, actions: [COUNTERSIGN] }),
  'maintenance', `Change #${300 + i} was merged on the forge without a countersign.`))
const IDLE_HARNESS = lane({ ...HARNESS, id: 'approve_harness-m9', needs_you: false, actions: [action({ kind: 'approve_harness', label: 'Approve harness', confirmation: 'hold_or_sha', pins: { expected_digest: 'feedbeef00' } })] },
  'maintenance', 'No workstream is waiting on this harness.')
const CALM = [...MAINT, IDLE_HARNESS]
const calmInbox = (items: unknown[] = CALM) => ({ ...inboxOf(items, 0), summary: { ...inboxOf(items, 0).summary, maintenance_count: inLane(items as never[], 'maintenance').length } })

describe('Work tab: served lanes', () => {
  test('laneOf reads the served lane; an older gateway (no or unknown lane) splits by needs_you, never into maintenance', () => {
    expect([laneOf({ needs_you: true, lane: 'needs_you' }), laneOf({ needs_you: false, lane: 'handled' }), laneOf({ needs_you: false, lane: 'maintenance' })]).toEqual(['needs_you', 'handled', 'maintenance'])
    expect([laneOf({ needs_you: true }), laneOf({ needs_you: false }), laneOf({ needs_you: false, lane: 'later' }), laneOf({ needs_you: true, lane: null })]).toEqual(['needs_you', 'handled', 'handled', 'needs_you'])
    expect(inLane([LAND, HANDLED, ...CALM], 'maintenance').map(i => i.id)).toEqual(CALM.map(i => i.id))
  })

  test('calm (five maintenance items): Nothing needs you, a closed Maintenance · 5, no warn tone, no hold, no Work count', () => {
    v2Env(ok(calmInbox()))
    const tree = at(mountArea('page'), '#/factonio?tab=work')
    expect([normText(get(list(tree), hasCls('fc2-calm-title'))), gateSections(tree)]).toEqual(['Nothing needs you', [{ section: 'maintenance', head: 'Maintenance · 5 (nothing is waiting on these)', ids: [] }]])
    const maint = get(list(tree), byAttr('data-section', 'maintenance'))
    expect([get(maint, hasCls('fc2-disc-btn')).props['aria-expanded'], findAll(tree, byAttr('data-tone', 'warn')).length, findAll(tree, hasCls('fc2-hold')).length]).toEqual(['false', 0, 0])
    expect([find(tree, byAttr('data-badge', 'need-you')), normText(get(detail(tree), byAttr('data-empty', 'not-found')))]).toEqual([null, 'Nothing is selected Pick a gate or a workstream on the left.'])
    // An older gateway serving the same items without lanes: no Maintenance section, they read as being handled.
    v2Env(ok(inboxOf(CALM.map(({ lane: _l, lane_reason: _r, ...rest }) => rest), 0)))
    expect(gateSections(at(mountArea('page'), '#/factonio?tab=work')).map(s => s.section)).toEqual(['being-handled'])
  })

  test('Maintenance opens while its item is selected: dash glyph and lane_reason rows; the detail shows why and its served actions unfilled', () => {
    v2Env(ok(calmInbox([LAND, HANDLED, ...CALM])))
    const m = mountArea('page')
    let tree = at(m, `#/factonio?tab=work&item=${IDLE_HARNESS.id}`)
    expect(gateSections(tree).map(s => [s.head, s.ids.length])).toEqual([['Needs you · 1', 1], ['Being handled · 1 (nothing needed from you)', 1], ['Maintenance · 5 (nothing is waiting on these)', 5]])
    const row = pickById(tree, IDLE_HARNESS.id)
    expect([normText(get(row, hasCls('fc2-pick-sub'))), get(row, n => n.type === 'svg').props['aria-label'], get(row, n => n.type === 'svg').props['data-glyph']]).toEqual([IDLE_HARNESS.lane_reason, 'Maintenance', 'dash'])
    const g = gate(tree)
    const acts = get(g, hasCls('fc2-item-act'))
    expect([g.props['data-lane'], normText(get(g, hasCls('fc2-lane-reason'))), acts.props['data-emphasis'], findAll(acts, hasCls('fc2-hold')).length, findAll(g, hasCls('fc2-btn--pri')).length])
      .toEqual(['maintenance', 'No workstream is waiting on this harness.', undefined, 1, 0])
    // A blocker's first action is the page's one filled action; a being-handled gate has none.
    tree = at(m, `#/factonio?tab=work&item=${LAND.id}`)
    expect([gate(tree).props['data-lane'], get(gate(tree), hasCls('fc2-item-act')).props['data-emphasis'], get(list(tree), byAttr('data-section', 'maintenance')).props['data-section']]).toEqual(['needs_you', 'primary', 'maintenance'])
    expect(get(get(list(tree), byAttr('data-section', 'maintenance')), hasCls('fc2-disc-btn')).props['aria-expanded']).toBe('false')
    expect([gate(at(m, `#/factonio?tab=work&item=${HANDLED.id}`)).props['data-lane'], find(gate(at(m, `#/factonio?tab=work&item=${HANDLED.id}`)), hasCls('fc2-item-act'))]).toEqual(['handled', null])
  })
})
