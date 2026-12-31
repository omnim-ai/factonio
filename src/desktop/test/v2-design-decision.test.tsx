// The owner's Design decision (#635): a confirmed Approve design / Request revision, from Needs you or the Inspector,
// announces the served outcome (a warning when no session was asked to continue) and keeps it as text in the
// Inspector's Design step after the refresh removes the actions and the item; a success without delivery
// information gets neutral feedback; a replacement Design Card's actions drop the previous outcome.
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
const design = (option: string, label: string, question = 'e_aa1234567890') => ({
  kind: 'decide', label, consequence_label: `${label}.`, enabled: true, disabled_reason: null, endpoint: '/v2/decide', method: 'POST',
  pins: { stream: WS, question, digest: 'c'.repeat(64), option }, confirmation: 'confirm', accepts_idempotency_key: false,
  inputs: [{ name: 'note', label: 'Note', type: 'multiline', required: option === 'change_design', max_length: 4000 }],
})
const APPROVE = design('approve_design', 'Approve design')
const REVISE = design('change_design', 'Request revision')
const detailOf = (actions: unknown[], awaiting = true) => ({
  workstream: WS, title: 'Preferences', repo: 'acme/ui', mode: 'feature', status: 'needs_you', status_label: 'Needs you', tone: 'warn',
  framing: { define: 'done', design: awaiting ? 'awaiting' : 'done' }, planned_units: null, done_units: 0, running_count: 0, needs_you_count: 1,
  latest_activity_ms: null, created_ms: null, version: 'v1', arenas: [], actions, units: [],
  framing_steps: [{ phase: 'define', label: 'Define', status: 'pass', need: null }, { phase: 'design', label: 'Design', status: awaiting ? 'awaiting' : 'pass',
    need: awaiting ? { kind: 'approve_design', item_id: 'approve_design-1' } : null }],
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
const outcome = (tree: unknown): string => normText(get(tree, byAttr('id', 'fc2-stage-panel'), 'Design step'))
const notice = (kind: string, message: string, id: string) => `${kind === 'approve_design' ? APPROVE.label : REVISE.label} · ${message} (${id})`

/** Confirm a choice with a note. The refresh clears both actions and item. */
async function decide(answer: unknown, kind = 'approve_design', from = INSPECT): Promise<{ m: Mounted; tree: unknown }> {
  serve(detailOf([]), [itemOf([APPROVE, REVISE])])
  const m = mountArea('page', { rest: (_p, o) => (o?.method === 'POST' ? answer : {}) })
  const render = (mm: Mounted): unknown => atLocation(from, () => { mm.render(); return mm.render() })
  let tree = render(m)
  const act = get(tree, n => n.props['data-kind'] === 'decide' && n.props['className'] === 'fc2-act' && normText(n) === (kind === 'approve_design' ? APPROVE.label : REVISE.label), kind)
  fire(find(act, byAttr('data-action', 'open-confirm')))
  tree = render(m)
  const why = get(tree, n => n.type === 'textarea' && n.props['name'] === 'note', 'note')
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
    for (const kind of ['approve_design', 'change_design']) {
      for (const notified of [true, false]) {
        test(`${where}, ${kind}, notified ${notified}: the served message is announced and the Inspector keeps it`, async () => {
          const message = kind === 'approve_design'
            ? (notified ? 'Approval recorded. The session was notified.' : 'Approval recorded. Notification is pending.')
            : (notified ? 'Request recorded. Design Card t_50973a82 delivers your request.' : 'Request recorded. Delivery to Design is pending.')
          const { m, tree } = await decide({ ok: true, decision_id: 'e_123456789abc', delivery: notified ? 'done' : 'pending', message }, kind, from)
          const posts = m.posts().filter(p => p.path === '/v2/decide')
          expect([posts.length, (posts[0]?.opts?.body as Rec | undefined)?.['option']]).toEqual([1, kind])
          expect(find(tree, byAttr('data-kind', 'decide'))).toBeNull()
          expect(said()).toEqual([[notified ? 'success' : 'warning', notice(kind, message, 'e_123456789abc')]])
          expect(outcome(render(m))).toContain(message)
        })
      }
    }
  }

  test('a receipt without a delivery message stays neutral in Needs you and the Inspector', async () => {
    const { m } = await decide({ ok: true, decision_id: 'e_123456789abc' }, 'approve_design', NEEDS_YOU.card)
    expect(said()).toEqual([['success', notice('approve_design', 'Answer recorded.', 'e_123456789abc')]])
    expect(outcome(render(m))).toContain('Answer recorded.')
  })

  test('an unrelated action keeps the generic success notice and keeps no Design outcome', async () => {
    const note = { ...APPROVE, kind: 'record_note', endpoint: '/trail/decisions', label: 'Record note', pins: { workstream: WS, decision: 'note', phase: 'design' }, inputs: [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000 }] }
    serve(detailOf([APPROVE]), [itemOf([note])])
    const m = mountArea('page', { rest: (_p, o) => (o?.method === 'POST' ? { ok: true, notified: false, message: 'x' } : {}) })
    const draw = (): unknown => atLocation(NEEDS_YOU.card, () => { m.render(); return m.render() })
    fire(find(draw(), byAttr('data-action', 'open-confirm')))
    ;(get(draw(), n => n.type === 'textarea', 'why').props['onChange'] as (e: unknown) => void)({ target: { value: 'n' } })
    fire(find(draw(), byAttr('data-action', 'confirm')))
    await tick()
    serve(detailOf([], false), [])
    expect(said()).toEqual([['success', 'Record note · done']])
    expect(outcome(render(m))).not.toContain('Recorded')
  })
})

describe('Design decision outcome in the Inspector', () => {
  test('accepted: the served message stays as text after the refresh clears actions and item; no warning', async () => {
    const message = 'Approval recorded. The session was notified.'
    const { m, tree } = await decide({ ok: true, decision_id: 'e_123456789abc', delivery: 'done', message })
    const posts = m.posts().filter(p => p.path === '/v2/decide')
    expect([posts.length, (posts[0]?.opts?.body as Rec | undefined)?.['option']]).toEqual([1, 'approve_design'])
    expect(warnings()).toEqual([])
    expect(outcome(tree)).toContain(message)
  })

  test('undeliverable revision and replay: the served guidance stays and raises a warning; nothing claims a start', async () => {
    for (const [answer, kind] of [
      [{ ok: true, decision_id: 'e_123456789abc', delivery: 'pending', message: 'Request recorded. Delivery to Design is pending.' }, 'change_design'],
      [{ ok: true, decision_id: 'e_123456789abc', delivery: 'pending', replayed: true, message: 'Approval already recorded. Nothing new was written. Notification is pending.' }, 'approve_design'],
      [{ ok: true, decision_id: 'e_123456789abc', delivery: 'refused', message: 'The request no longer applies.' }, 'change_design'],
    ] as const) {
      env.notifications.length = 0
      const { tree } = await decide(answer, kind)
      expect(warnings()).toEqual([notice(kind, answer.message, answer.decision_id)])
      expect(outcome(tree)).toContain(answer.message)
      expect(normText(get(tree, n => n.props['id'] === 'fc2-stage-panel', 'stage panel'))).not.toMatch(/Build started|revision started/i)
    }
  })

  test('absent or malformed delivery message: neutral feedback, never a guessed notification', async () => {
    for (const message of [undefined, true]) {
      env.notifications.length = 0
      const { tree } = await decide({ ok: true, decision_id: 'e_123456789abc', message })
      expect(warnings()).toEqual([])
      expect(outcome(tree)).toContain('Answer recorded.')
      expect(outcome(tree)).not.toContain('notified')
    }
  })

  test('a replacement Design Card offered later drops the previous outcome', async () => {
    const { m } = await decide({ ok: true, decision_id: 'e_123456789abc', message: 'Asked to continue.' })
    const next = design('approve_design', 'Approve design', 'e_aa1234567891')
    serve(detailOf([next]), [itemOf([next])])
    expect(outcome(render(m))).not.toContain('Asked to continue.')
  })
})
