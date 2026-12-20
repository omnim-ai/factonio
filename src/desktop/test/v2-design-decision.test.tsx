// The owner's Design decision (#635): a confirmed Approve design / Request revision, from Needs you or the Inspector,
// announces the served outcome (a warning when no session was asked to continue) and keeps it as text in the
// Inspector's Design step after the refresh removes the actions and the item; an older server's success (no wake
// fields) gets neutral feedback; a replacement Design Card's actions drop the previous outcome.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { Mounted, QueryResult } from './harness'
import { atLocation, byAttr, env, find, fire, get, mountArea, normText, tick } from './harness'

type Rec = Record<string, unknown>
const WS = 'acme-ui-i635'
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const CAPS = ['v2_inbox', 'v2_meta_taxonomy', 'v2_refresh', 'v2_repos', 'v2_trail', 'v2_workstreams']
const STATUS = { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: null }
const TAXONOMY = { version: '1', decision_types: [], results: [], categories: [], inbox_kinds: [], phases: [], stages: [], workstream_statuses: [] }
const TRAIL = { items: [], next_cursor: null, has_more: false, total_count: 0, facets: {} }
const WHY = { name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000 }
const design = (kind: string, label: string, card = 't_design') => ({
  kind, label, consequence_label: `${label}.`, enabled: true, disabled_reason: null, endpoint: '/trail/decisions', method: 'POST',
  pins: { decision: kind, phase: 'design', workstream: WS, card_id: card }, inputs: [WHY], confirmation: 'confirm', accepts_idempotency_key: true,
})
const APPROVE = design('approve_design', 'Approve design')
const REVISE = design('request_design_revision', 'Request revision')
const detailOf = (actions: unknown[], awaiting = true) => ({
  workstream: WS, title: 'Preferences', repo: 'acme/ui', mode: 'feature', status: 'needs_you', status_label: 'Needs you', tone: 'warn',
  framing: { define: 'done', design: awaiting ? 'awaiting' : 'done' }, planned_units: null, done_units: 0, running_count: 0, needs_you_count: 1,
  latest_activity_ms: null, created_ms: null, version: 'v1', arenas: [], actions, units: [],
})
const itemOf = (actions: unknown[]) => ({
  id: 'approve_design-1', kind: 'approve_design', needs_you: true, title: 'Approve design', sentence: 'A design waits for your approval.',
  context: 'Preferences', workstream: WS, unit_key: null, repo: 'acme-ui', card_id: 't_design', created_ms: null, deep_link: '', actions,
})
const inboxOf = (items: unknown[]) => ({ scope: 'global', version: 'i', summary: { need_you_count: items.length, running_count: 0, preview: [] }, items })

let answers: Record<string, unknown> = {}
const serve = (detail: unknown, items: unknown[]) => {
  answers = { status: STATUS, taxonomy: TAXONOMY, repos: { defaults: {}, repos: [] }, trail: TRAIL, workstream: detail, inbox: inboxOf(items) }
}
beforeEach(() => {
  env.notifications.length = 0
  env.queryData = { v2: (o: UseQueryOptions<unknown>) => (String(o.queryKey[2]) in answers ? ok(answers[String(o.queryKey[2])]) : LOADING) }
})
afterEach(() => { env.queryData = {} })

const INSPECT = `#/factonio?tab=work&ws=${WS}&stage=design`
const render = (m: Mounted): unknown => atLocation(INSPECT, () => { m.render(); return m.render() })
const outcome = (tree: unknown): string | null => {
  const hit = find(tree, byAttr('data-part', 'design-outcome'))
  return hit === null ? null : normText(hit.node)
}

/** Confirm `kind` with a typed why at `from` against a server answering `answer`; then the refresh clears the
 * decision and the tree is drawn there again. */
async function decide(answer: unknown, kind = 'approve_design', from = INSPECT): Promise<{ m: Mounted; tree: unknown }> {
  serve(detailOf([APPROVE, REVISE]), [itemOf([APPROVE, REVISE])])
  const m = mountArea('page', { rest: (_p, o) => (o?.method === 'POST' ? answer : {}) })
  const render = (mm: Mounted): unknown => atLocation(from, () => { mm.render(); return mm.render() })
  let tree = render(m)
  const act = get(tree, n => n.props['data-kind'] === kind && n.props['className'] === 'fc2-act', kind)
  fire(find(act, byAttr('data-action', 'open-confirm')))
  tree = render(m)
  const why = get(tree, n => n.type === 'textarea' && n.props['name'] === 'why', 'why')
  ;(why.props['onChange'] as (e: unknown) => void)({ target: { value: 'Looks good' } })
  tree = render(m)
  fire(find(tree, byAttr('data-action', 'confirm')))
  await tick()
  serve(detailOf([], false), [])
  return { m, tree: render(m) }
}

const warnings = () => env.notifications.filter(n => (n as Rec)['kind'] === 'warning').map(n => (n as Rec)['message'])
const said = () => env.notifications.map(n => [(n as Rec)['kind'], (n as Rec)['message']])

describe('Design decision outcome from Needs you', () => {
  const NEEDS_YOU = { row: '#/factonio?tab=work', card: '#/factonio?tab=work&item=approve_design-1' }
  for (const [where, from] of Object.entries(NEEDS_YOU)) {
    for (const kind of ['approve_design', 'request_design_revision']) {
      for (const notified of [true, false]) {
        test(`${where}, ${kind}, notified ${notified}: the served message is announced and the Inspector keeps it`, async () => {
          const message = notified ? 'Decision recorded. The chat was asked to continue with it.'
            : 'Decision recorded, but Factonio could not reach the Workstream\u2019s chat: continue in that chat.'
          const { m, tree } = await decide({ ok: true, decision: { id: 'd_9' }, notified, message }, kind, from)
          const posts = m.posts().filter(p => p.path === '/trail/decisions')
          expect([posts.length, (posts[0]?.opts?.body as Rec | undefined)?.['decision']]).toEqual([1, kind])
          expect(find(tree, byAttr('data-kind', kind))).toBeNull()
          expect(said()).toEqual([[notified ? 'success' : 'warning', message]])
          expect(outcome(render(m))).toBe(message)
        })
      }
    }
  }

  test('an older server from Needs you: neutral feedback, no guessed delivery, the Inspector keeps it', async () => {
    const { m } = await decide({ ok: true, decision: { id: 'd_8' } }, 'approve_design', NEEDS_YOU.card)
    const recorded = 'Decision recorded. If the Workstream\u2019s chat does not continue with it, continue there.'
    expect([said(), outcome(render(m))]).toEqual([[['info', recorded]], recorded])
  })

  test('an unrelated action keeps the generic success notice and keeps no Design outcome', async () => {
    const note = { ...APPROVE, kind: 'record_note', label: 'Record note', pins: { ...APPROVE.pins, decision: 'note' } }
    serve(detailOf([APPROVE]), [itemOf([note])])
    const m = mountArea('page', { rest: (_p, o) => (o?.method === 'POST' ? { ok: true, notified: false, message: 'x' } : {}) })
    const draw = (): unknown => atLocation(NEEDS_YOU.card, () => { m.render(); return m.render() })
    fire(find(draw(), byAttr('data-action', 'open-confirm')))
    ;(get(draw(), n => n.type === 'textarea', 'why').props['onChange'] as (e: unknown) => void)({ target: { value: 'n' } })
    fire(find(draw(), byAttr('data-action', 'confirm')))
    await tick()
    serve(detailOf([], false), [])
    expect([said(), outcome(render(m))]).toEqual([[['success', 'Record note \u00b7 done']], null])
  })
})

describe('Design decision outcome in the Inspector', () => {
  test('accepted: the served message stays as text after the refresh clears actions and item; no warning', async () => {
    const message = 'Decision recorded. The Workstream\u2019s chat was asked to continue with it.'
    const { m, tree } = await decide({ ok: true, decision: { id: 'd_1' }, notified: true, message })
    const posts = m.posts().filter(p => p.path === '/trail/decisions')
    expect([posts.length, (posts[0]?.opts?.body as Rec | undefined)?.['decision']]).toEqual([1, 'approve_design'])
    expect([outcome(tree), warnings()]).toEqual([message, []])
  })

  test('undeliverable revision and replay: the served guidance stays and raises a warning; nothing claims a start', async () => {
    for (const [answer, kind] of [
      [{ ok: true, decision: { id: 'd_2' }, notified: false, message: 'Decision recorded, but Factonio could not reach the Workstream\u2019s chat: continue there.' }, 'request_design_revision'],
      [{ ok: true, decision: { id: 'd_2' }, replayed: true, notified: false, message: 'Already recorded; no new wake was sent.' }, 'approve_design'],
    ] as const) {
      env.notifications.length = 0
      const { tree } = await decide(answer, kind)
      expect([outcome(tree), warnings()]).toEqual([answer.message, [answer.message]])
      expect(normText(get(tree, n => n.props['id'] === 'fc2-stage-panel', 'stage panel'))).not.toMatch(/Build started|revision started/i)
    }
  })

  test('an older server or malformed wake fields: neutral feedback, never a guessed notification', async () => {
    for (const answer of [{ ok: true, decision: { id: 'd_3' } }, { ok: true, decision: { id: 'd_3' }, notified: 'yes', message: 'Chat woken.' }]) {
      env.notifications.length = 0
      const { tree } = await decide(answer)
      expect([outcome(tree), warnings()]).toEqual(['Decision recorded. If the Workstream\u2019s chat does not continue with it, continue there.', []])
    }
  })

  test('a replacement Design Card offered later drops the previous outcome', async () => {
    const { m } = await decide({ ok: true, decision: { id: 'd_4' }, notified: true, message: 'Asked to continue.' })
    const next = design('approve_design', 'Approve design', 't_design2')
    serve(detailOf([next]), [itemOf([next])])
    expect(outcome(render(m))).toBeNull()
  })
})
