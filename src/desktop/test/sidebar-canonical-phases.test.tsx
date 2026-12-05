// Rendered sidebar parity: cards on canonical wire phases (`build`, `verify-code`, `verify-behavior`)
// render every stage detail exactly like the same cards on legacy phases (`implement`, `verify-diff`,
// `verify-blackbox`): stage card selection, vendor lanes, disagreement, durations and the blocked
// Build question with its Reply action.
import { describe, expect, test } from 'bun:test'
import type { HostNode } from './harness'
import { byCls, env, expandDisclosures, find, findAll, makeStorage, mountPane, normText, selectStage, unitByKey } from './harness'

const T = 'acme-api-canon'
const at = (s: number) => 1_800_000_000 + s
const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const pr = (n: number) => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const c = (o: Record<string, unknown> & { at?: number }) => ({ ...base, workstream: T, status: 'done', created_at: at(o.at ?? 0), ...o })
const lane = (vendor: string) => ({ panel_id: 'vp_canon01', panel_vendor: vendor, provider: vendor, model: `${vendor}-model` })

const LEGACY = [
  c({ id: 'def', phase: 'define', title: '[define] spec', at: 0 }),
  c({ id: 'i68', phase: 'implement', title: '[build] Capture retries', pr: pr(68), at: 1, active_duration_seconds: 1080 }),
  c({ id: 'd68a', phase: 'verify-diff', verdict: 'pass', title: '[verify:code] acme/api#68 [panel:anthropic]', pr: pr(68), parents: ['i68'], at: 2, active_duration_seconds: 384, ...lane('anthropic') }),
  c({ id: 'd68o', phase: 'verify-diff', verdict: 'reject', title: '[verify:code] acme/api#68 [panel:openai]', summary: 'Retry loop drops the idempotency key.', pr: pr(68), parents: ['i68'], at: 2, active_duration_seconds: 432, ...lane('openai') }),
  c({ id: 'b68a', phase: 'verify-blackbox', verdict: 'pass', title: '[verify:behavior] acme/api#68 [panel:anthropic]', pr: pr(68), parents: ['i68'], at: 3, active_duration_seconds: 720, ...lane('anthropic') }),
  c({ id: 'b68o', phase: 'verify-blackbox', verdict: 'pass', title: '[verify:behavior] acme/api#68 [panel:openai]', pr: pr(68), parents: ['i68'], at: 3, active_duration_seconds: 700, ...lane('openai') }),
  c({ id: 'i70', phase: 'implement', status: 'blocked', block_kind: 'needs_input', block_reason: 'Redis with a 24h TTL, or Postgres?', title: '[build] Idempotency key store', pr: pr(70), at: 4, active_duration_seconds: 1080 }),
]
const CANON: Readonly<Record<string, string>> = { implement: 'build', 'verify-diff': 'verify-code', 'verify-blackbox': 'verify-behavior' }
const canonical = LEGACY.map((card: Record<string, unknown>) => ({ ...card, phase: CANON[String(card['phase'])] ?? card['phase'] }))

function mount(cards: unknown[]) {
  env.queryData = {
    cards: { data: { cards, workstreams: { [T]: { mode: 'feature', max_retries: 3, merged_prs: [] } } }, isLoading: false, isError: false },
    trail: { data: { decisions: [] }, isLoading: false, isError: false },
  }
  const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
  return { m, tree: expandDisclosures(m, m.render()) }
}

const UNITS = ['pr:acme/api#68', 'pr:acme/api#70']
const STAGES = ['build', 'code', 'behavior', 'gate']

/** Rendered text of the default view plus every unit with each stage detail selected in turn. */
function views(cards: unknown[]): Record<string, string> {
  const { m, tree: first } = mount(cards)
  const out: Record<string, string> = { default: normText(first) }
  let tree = first
  for (const key of UNITS) {
    for (const stage of STAGES) {
      tree = expandDisclosures(m, selectStage(m, tree, key, stage))
      out[`${key}:${stage}`] = normText(unitByKey(tree, key))
    }
  }
  return out
}

const detailOf = (tree: unknown, key: string): HostNode | null => find(unitByKey(tree, key), byCls('fc-sb-detail'))?.node ?? null

describe('canonical wire phases render like legacy ones', () => {
  const legacy = views(LEGACY)
  const canon = views(canonical)

  test('every unit stage detail and the default view read identically', () => {
    expect(Object.keys(canon)).toEqual(Object.keys(legacy))
    for (const k of Object.keys(legacy)) expect([k, canon[k]]).toEqual([k, legacy[k]])
  })

  test('the fixture exercises vendor lanes, disagreement, durations and the blocked Build reply', () => {
    const code = canon['pr:acme/api#68:code'] ?? ''
    expect(code).not.toContain('Not started in this round yet.')
    for (const s of ['anthropic', 'openai', 'Retry loop drops the idempotency key.', '6m 24s', '7m 12s']) expect(code).toContain(s)
    expect(canon['pr:acme/api#68:build']).toContain('18m 0s')
    const build70 = canon['pr:acme/api#70:build'] ?? ''
    expect(build70).not.toContain('No Build card in this round yet.')
    expect(build70).toContain('Redis with a 24h TTL, or Postgres?')
  })

  test('the blocked canonical Build card keeps its Reply action', () => {
    const { m, tree } = mount(canonical)
    const selected = selectStage(m, tree, 'pr:acme/api#70', 'build')
    const detail = detailOf(selected, 'pr:acme/api#70')
    expect(detail?.props['data-stage']).toBe('build')
    const replies = findAll(detail, n => /reply/i.test(String(n.props['data-action'] ?? '')))
    expect(replies.length).toBeGreaterThan(0)
  })
})
